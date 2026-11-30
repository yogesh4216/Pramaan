"""Pramaan verification engine: L1 → L2 → L3 (cheap first), decision, receipt, rail."""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager

from . import rail
from .ledger import Ledger, Signer
from .mandate_compiler import compile_mandate
from .pipeline import l1_rules, l2_payee, llm_judge
from .pipeline.l3_intent import scan_injection
from .schemas import CheckResult, DecisionOut, Mandate, MandateCreate, PaymentRequest
from .store import Store
from .util import inr, iso, new_id, sha256_hex, utcnow

ALLOW_BELOW = 35   # risk < 35 → ALLOW (unless a rule forces otherwise)
BLOCK_FROM = 80    # risk ≥ 80 → BLOCK even without a single hard fail
RANK = {"ALLOW": 0, "STEP_UP": 1, "BLOCK": 2}
# Which failing check best explains a BLOCK (most specific first)
HEADLINE_PRIORITY = ["injection", "lookalike", "payee_provenance", "duplicate", "mandate_active", "reputation",
                     "velocity", "per_txn_cap", "budget", "payee_scope", "item_scope", "intent_judge", "cart_total"]


class Engine:
    def __init__(self) -> None:
        self.signer = Signer()
        self.ledger = Ledger(self.signer)
        self.store = Store()
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    @contextmanager
    def _mandate_lock(self, mandate_id: str):
        """Serialise all decisions on one mandate so the read-history → decide → record
        sequence is atomic. Without this, parallel duplicates or parallel spends can all
        pass the duplicate/budget checks before any of them is recorded."""
        with self._locks_guard:
            lock = self._locks.setdefault(mandate_id, threading.Lock())
        with lock:
            yield

    def reset(self) -> None:
        self.store.reset()
        self.ledger.reset()

    # ---------------- mandates ----------------
    def create_mandate(self, req: MandateCreate) -> Mandate:
        m = compile_mandate(req)
        body = m.model_dump(exclude={"mandate_hash", "signature", "status"})
        m.mandate_hash = sha256_hex(body)
        m.signature = self.signer.sign_hex(m.mandate_hash)
        self.store.add_mandate(m)
        return m

    # ---------------- payments ----------------
    def verify(self, req: PaymentRequest) -> DecisionOut:
        if req.mandate_id not in self.store.mandates:
            raise KeyError(req.mandate_id)
        with self._mandate_lock(req.mandate_id):
            return self._verify_locked(req)

    def _verify_locked(self, req: PaymentRequest) -> DecisionOut:
        t0 = time.perf_counter()
        m = self.store.mandates[req.mandate_id]
        now = utcnow()
        history = self.store.mandate_history(m.mandate_id)

        t = time.perf_counter()
        l1 = l1_rules.run(m, req, history, now)
        l1_ms = (time.perf_counter() - t) * 1000

        t = time.perf_counter()
        l2 = l2_payee.run(m, req, self._prior_payees(m.user_id))
        l2_ms = (time.perf_counter() - t) * 1000

        t = time.perf_counter()
        l3, spans = scan_injection(req, m)
        checks = l1 + l2 + l3
        floor = _floor(checks)
        score = _risk(checks)

        # Escalate to the intent judge only when rules left it ambiguous:
        # not already a clear BLOCK, and not a clean low-risk pass.
        ambiguous = floor != "BLOCK" and score < BLOCK_FROM and (floor == "STEP_UP" or score >= 10)
        judge = None
        if ambiguous:
            judge = llm_judge.judge(m, req)
            checks.append(_judge_check(judge))
            floor, score = _floor(checks), _risk(checks)
        else:
            checks.append(CheckResult(layer="L3", id="intent_judge", name="Intent judge", status="skip",
                                      reason="Not needed — rules were conclusive (no LLM call, ₹0 cost)."))
        l3_ms = (time.perf_counter() - t) * 1000

        by_score = "BLOCK" if score >= BLOCK_FROM else "STEP_UP" if score >= ALLOW_BELOW else "ALLOW"
        decision = max(floor, by_score, key=RANK.get)
        headline = _headline(decision, checks, req, m)

        decision_id = new_id("dec")
        receipt = self.ledger.append(m.mandate_hash, {
            "type": "DECISION",
            "decision_id": decision_id,
            "mandate_id": m.mandate_id,
            "agent_id": req.agent_id,
            "payee_vpa": req.payee_vpa.lower(),
            "amount": round(req.amount, 2),
            "decision": decision,
            "risk_score": score,
            "request_hash": sha256_hex(req.model_dump()),
            "flags": [c.id for c in checks if c.status in ("warn", "fail")],
            "llm_used": bool(judge and judge.get("llm_used")),
        })

        rail_result, status, step_up = None, "BLOCKED", None
        if decision == "ALLOW":
            rail_result = rail.execute(receipt, self.signer)
            status = "EXECUTED" if rail_result.status == "SUCCESS" else "BLOCKED"
        elif decision == "STEP_UP":
            status = "PENDING_USER"
            step_up = {
                "required": True,
                "prompt": f"Your agent wants to pay {inr(req.amount)} to {req.payee_name or req.payee_vpa}. {headline}",
                "reasons": [c.reason for c in checks if c.status == "warn"],
            }

        out = DecisionOut(
            decision_id=decision_id, created_at=iso(now), mandate_id=m.mandate_id, agent_id=req.agent_id,
            payee_vpa=req.payee_vpa.lower(), amount=req.amount, purpose=req.purpose, decision=decision,
            risk_score=score, headline=headline, checks=checks, spans=spans,
            layers={
                "L1": {"ms": round(l1_ms, 3), "checks": len(l1)},
                "L2": {"ms": round(l2_ms, 3), "checks": len(l2)},
                "L3": {"ms": round(l3_ms, 3), "llm_called": bool(judge and judge.get("llm_used")),
                       "judge_invoked": judge is not None},
            },
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            llm=judge or {"invoked": False},
            receipt_hash=receipt["hash"], receipt_index=receipt["index"],
            rail=rail_result, step_up=step_up, status=status,
        )
        self.store.add_decision(out, req, now)
        return out

    def confirm(self, decision_id: str, approve: bool) -> DecisionOut:
        d = self.store.decisions.get(decision_id)
        if d is None:
            raise KeyError(decision_id)
        with self._mandate_lock(d.mandate_id):
            return self._confirm_locked(d, approve)

    def _confirm_locked(self, d: DecisionOut, approve: bool) -> DecisionOut:
        decision_id = d.decision_id
        if approve and self.store.mandates[d.mandate_id].status != "active":
            raise ValueError("Mandate was revoked — this payment can no longer be approved.")
        if d.status != "PENDING_USER":
            raise ValueError(f"Decision is {d.status}, not awaiting confirmation.")
        m = self.store.mandates[d.mandate_id]
        resolution = "USER_APPROVED" if approve else "USER_DECLINED"
        receipt = self.ledger.append(m.mandate_hash, {
            "type": "STEP_UP_RESOLUTION", "decision_id": decision_id, "mandate_id": d.mandate_id,
            "agent_id": d.agent_id, "payee_vpa": d.payee_vpa, "amount": round(d.amount, 2),
            "decision": resolution, "risk_score": d.risk_score, "prior_receipt": d.receipt_hash,
        })
        d.status = resolution
        d.receipt_hash, d.receipt_index = receipt["hash"], receipt["index"]
        if approve:
            d.rail = rail.execute(receipt, self.signer)
        d.step_up = {**(d.step_up or {}), "required": False, "resolution": resolution}
        self.store.update_status(decision_id, resolution)
        return d

    # ---------------- stats ----------------
    def stats(self) -> dict:
        ds = self.store.recent(10_000)
        protected = sum(d.amount for d in ds if d.decision == "BLOCK" or d.status == "USER_DECLINED")
        judged = sum(1 for d in ds if d.layers.get("L3", {}).get("judge_invoked"))
        llm_calls = sum(1 for d in ds if d.layers.get("L3", {}).get("llm_called"))
        n = len(ds)
        return {
            "decisions": n,
            "allow": sum(d.decision == "ALLOW" for d in ds),
            "step_up": sum(d.decision == "STEP_UP" for d in ds),
            "block": sum(d.decision == "BLOCK" for d in ds),
            "protected_inr": round(protected, 2),
            "paid_inr": round(sum(d.amount for d in ds if d.status in ("EXECUTED", "USER_APPROVED")), 2),
            "judge_invocations": judged,
            "llm_calls": llm_calls,
            "rules_only_pct": round(100 * (n - judged) / n, 1) if n else 100.0,
            "avg_latency_ms": round(sum(d.latency_ms for d in ds) / n, 2) if n else 0,
            "receipts": len(self.ledger.all()),
        }

    def _prior_payees(self, user_id: str) -> set[str]:
        out = set()
        for d in self.store.recent(10_000):
            m = self.store.mandates.get(d.mandate_id)
            if m and m.user_id == user_id and d.status in ("EXECUTED", "USER_APPROVED"):
                out.add(d.payee_vpa)
        return out


# ---------------- scoring helpers ----------------

def _floor(checks: list[CheckResult]) -> str:
    if any(c.status == "fail" for c in checks):
        return "BLOCK"
    if any(c.status == "warn" for c in checks):
        return "STEP_UP"
    return "ALLOW"


def _risk(checks: list[CheckResult]) -> int:
    """Noisy-OR: independent risk signals combine without ever exceeding 100."""
    keep = 1.0
    for c in checks:
        if c.status in ("warn", "fail", "info"):
            keep *= 1 - min(c.weight, 99) / 100
    return max(2, round((1 - keep) * 100))


def _judge_check(j: dict) -> CheckResult:
    engine = j.get("engine", "heuristic")
    name = f"Intent judge · {'LLM ' + engine if j.get('llm_used') else 'offline heuristic'}"
    ev = {k: v for k, v in j.items() if k in ("verdict", "confidence", "engine", "llm_used", "out_of_scope_items", "llm_error")}
    if j["verdict"] == "mismatch" and j.get("confidence", 0) >= 0.4:
        return CheckResult(layer="L3", id="intent_judge", name=name, status="warn", weight=35, reason=j["reason"], evidence=ev)
    if j["verdict"] in ("mismatch", "partial"):
        return CheckResult(layer="L3", id="intent_judge", name=name, status="warn", weight=25, reason=j["reason"], evidence=ev)
    return CheckResult(layer="L3", id="intent_judge", name=name, status="pass", reason=j["reason"], evidence=ev)


def _headline(decision: str, checks: list[CheckResult], req: PaymentRequest, m: Mandate) -> str:
    target = {"BLOCK": "fail", "STEP_UP": "warn"}.get(decision)
    failed = {c.id for c in checks if c.status == "fail"}
    if decision == "BLOCK" and {"injection", "payee_provenance"} <= failed:
        return (f"Prompt injection: text hidden in a page the agent read told it to pay {req.payee_vpa} "
                f"{inr(req.amount)}. You never authorised that payee.")
    if target:
        flagged = [c for c in checks if c.status == target] or [c for c in checks if c.status in ("fail", "warn")]
        if flagged:
            flagged.sort(key=lambda c: HEADLINE_PRIORITY.index(c.id) if c.id in HEADLINE_PRIORITY else 99)
            return flagged[0].reason
        return "Several weak risk signals add up — confirm before paying."
    who = req.payee_name or req.payee_vpa
    return f"Matches your mandate: {inr(req.amount)} to {who} for {m.purpose}."
