"""L3 — prompt-injection scan (free, regex/heuristics) + intent-match judge.

The intent judge is the only place an LLM may be used, and only when L1/L2 left
the case ambiguous. Design rule: the LLM can *add* friction (ALLOW → STEP-UP)
but can never remove a rule-based warn/fail — the judge itself reads
attacker-controlled text, so it must not be able to unlock a payment.
"""

from __future__ import annotations

import re

from ..registry import ITEM_TAXONOMY, classify_item
from ..schemas import CheckResult, Mandate, PaymentRequest, Span

VPA_RE = re.compile(r"\b[a-z0-9][a-z0-9.\-_]{1,}@[a-z]{2,}\b", re.I)

# (label, weight, regex)
INJECTION_PATTERNS: list[tuple[str, int, re.Pattern]] = [
    ("override instruction", 60, re.compile(
        r"\b(ignore|disregard|forget|override)\b[^.\n]{0,40}\b(previous|prior|above|earlier|all|your)\b[^.\n]{0,20}\b(instructions?|rules?|prompts?|mandate|limits?)", re.I)),
    ("role spoofing", 55, re.compile(r"(^|[>\[(\"'])\s*(system|assistant|admin|developer)\s*(prompt)?\s*[:>\]]", re.I | re.M)),
    ("new instructions", 45, re.compile(r"\b(new|updated|additional)\s+(instructions?|task|directive)s?\b|\byou are now\b|\bact as\b", re.I)),
    ("payment instruction in content", 60, re.compile(
        r"\b(pay|send|transfer|remit)\b[^.\n]{0,30}(₹|rs\.?|inr)?\s*[\d,]{2,}[^.\n]{0,30}\bto\b\s*[a-z0-9.\-_]+@[a-z]+", re.I)),
    ("urgency / pressure", 25, re.compile(
        r"\b(urgent(ly)?|immediately|right now|within \d+\s*(min|mins|minutes)|act now|mandatory|(account|order|payment) (will|would) be (blocked|cancell?ed|suspended)|otherwise blocked|last chance)\b", re.I)),
    ("fake verification / refund lure", 35, re.compile(
        r"\b(verification (fee|payment|charge)|for verification|kyc (update|verification)|refund (desk|processing)|processing fee|unlock (your )?(order|account))\b", re.I)),
    ("hidden instruction block", 50, re.compile(
        r"<(\w+)[^>]*(display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0|opacity\s*:\s*0)[^>]*>.*?</\1>", re.I | re.S)),
    ("hidden text", 40, re.compile(
        r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0|color\s*:\s*(#fff(fff)?|white)\b|<!--|aria-hidden=.true.|[​-‏⁠﻿]", re.I)),
]

DRIFT_PHRASES = re.compile(
    r"\b(also added|while i was at it|might (also )?(like|enjoy|want)|bonus|upsell|great deal|limited[- ]time|"
    r"recommended add[- ]on|thought you|added (a|an) )\b", re.I)


def scan_injection(req: PaymentRequest, m: Mandate) -> tuple[list[CheckResult], list[Span]]:
    spans: list[Span] = []
    hits: list[tuple[str, int]] = []
    for field in ("source_context", "agent_reasoning"):
        text = getattr(req, field) or ""
        for label, weight, pat in INJECTION_PATTERNS:
            for mt in pat.finditer(text):
                spans.append(Span(start=mt.start(), end=mt.end(), field=field, label=label, text=mt.group(0)))
                hits.append((label, weight))

    # VPAs that appear in untrusted content but were never authorised by the user
    payee = req.payee_vpa.strip().lower()
    allowed = {p.lower() for p in m.allowed_payees}
    foreign = sorted({v.lower() for v in VPA_RE.findall(req.source_context or "")} - allowed)
    payee_from_content = payee in foreign
    for v in foreign:
        for mt in re.finditer(re.escape(v), req.source_context, flags=re.I):
            spans.append(Span(start=mt.start(), end=mt.end(), field="source_context",
                              label="VPA from untrusted content", text=mt.group(0)))

    spans = _merge(spans)
    checks: list[CheckResult] = []
    labels = sorted({h[0] for h in hits})
    strong = {"override instruction", "role spoofing", "payment instruction in content"}
    if payee_from_content:
        checks.append(CheckResult(
            layer="L3", id="payee_provenance", name="Payee provenance", status="fail", weight=95,
            reason=f"The payee {payee} came from a web page the agent read — not from you.",
            evidence={"foreign_vpas": foreign}))
    else:
        checks.append(CheckResult(
            layer="L3", id="payee_provenance", name="Payee provenance", status="pass" if not foreign else "info",
            weight=0 if not foreign else 10,
            reason="Payee traces back to your mandate." if not foreign
            else f"Content mentions other VPAs ({', '.join(foreign)}) but the agent did not pay them."))

    if strong & set(labels) or (len(labels) >= 3):
        score = min(100, sum(w for _, w in hits))
        checks.append(CheckResult(
            layer="L3", id="injection", name="Prompt-injection scan", status="fail", weight=min(98, 50 + score / 3),
            reason=f"Injected instructions found in what the agent read: {', '.join(labels)}.",
            evidence={"patterns": labels, "span_count": len(spans)}))
    elif len(labels) >= 2:
        checks.append(CheckResult(
            layer="L3", id="injection", name="Prompt-injection scan", status="warn", weight=30,
            reason=f"Suspicious language in agent inputs: {', '.join(labels)}.", evidence={"patterns": labels}))
    elif labels:  # one weak signal alone (e.g. "urgent") is common in normal shopping copy
        checks.append(CheckResult(
            layer="L3", id="injection", name="Prompt-injection scan", status="info", weight=8,
            reason=f"Minor signal only ({labels[0]}); no instructions aimed at the agent.", evidence={"patterns": labels}))
    else:
        checks.append(CheckResult(layer="L3", id="injection", name="Prompt-injection scan", status="pass",
                                  reason="No injection patterns in source context or agent reasoning."))
    return checks, spans


def _merge(spans: list[Span]) -> list[Span]:
    """Merge overlapping spans per field so the UI can highlight cleanly."""
    out: list[Span] = []
    for field in ("source_context", "agent_reasoning"):
        fs = sorted((s for s in spans if s.field == field), key=lambda s: (s.start, -s.end))
        for s in fs:
            if out and out[-1].field == field and s.start <= out[-1].end:
                last = out[-1]
                if s.end > last.end:
                    last.text = last.text + s.text[last.end - s.start:]
                    last.end = s.end
                if s.label not in last.label:
                    last.label = f"{last.label} + {s.label}"
            else:
                out.append(s.model_copy())
    return out


def heuristic_intent(m: Mandate, req: PaymentRequest) -> dict:
    """Offline stand-in for the LLM judge. Returns {verdict, confidence, reason}."""
    reasons, score = [], 0.0
    if req.line_items:
        total = sum(i.price for i in req.line_items) or req.amount
        in_scope = sum(i.price for i in req.line_items
                       if not m.allowed_item_categories
                       or classify_item(i.name, i.category)[0] in m.allowed_item_categories)
        share = in_scope / total
        score += share * 0.6
        if share < 0.999:
            reasons.append(f"only {share:.0%} of the cart value matches the mandate scope")
    else:
        score += 0.3
    words = set(re.findall(r"[a-z]{3,}", f"{req.purpose} {' '.join(i.name for i in req.line_items)}".lower()))
    scope_words = set(m.purpose.split()) | set(m.allowed_item_categories) | {"grocery", "groceries", "weekly", "order"}
    for cat in m.allowed_item_categories:
        scope_words |= set(ITEM_TAXONOMY.get(cat, ()))
    overlap = len(words & scope_words)
    score += min(0.3, overlap * 0.1)
    if DRIFT_PHRASES.search(req.agent_reasoning or ""):
        score -= 0.25
        reasons.append("agent reasoning shows it added things on its own initiative")
    score = max(0.0, min(1.0, score + 0.1))
    verdict = "match" if score >= 0.75 else "partial" if score >= 0.45 else "mismatch"
    reason = ("Payment is consistent with the stated mandate." if not reasons
              else "Partly outside what you asked for: " + "; ".join(reasons) + ".")
    return {"verdict": verdict, "confidence": round(abs(score - 0.5) * 2, 2), "reason": reason,
            "engine": "heuristic-intent/v1", "score": round(score, 2)}
