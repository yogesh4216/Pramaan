"""Natural-language intent → structured, signed mandate.

Deterministic rule-based compiler (works offline, same output every time).
Every guess it makes is written into `assumptions` so the human can see
exactly what they are authorising before the agent spends anything.
"""

from __future__ import annotations

import re
from datetime import timedelta

from .registry import CATEGORY_KEYWORDS, ITEM_TAXONOMY, REGISTRY
from .schemas import Mandate, MandateCreate
from .util import inr, iso, new_id, utcnow

_AMOUNT = r"(?:₹|rs\.?|inr|rupees)\s*([\d,]+(?:\.\d+)?)\s*(k|thousand|lakh)?"
_MULT = {"k": 1_000, "thousand": 1_000, "lakh": 100_000}


def _amounts(text: str) -> list[tuple[int, float]]:
    out = []
    for m in re.finditer(_AMOUNT, text, flags=re.I):
        value = float(m.group(1).replace(",", ""))
        value *= _MULT.get((m.group(2) or "").lower(), 1)
        out.append((m.start(), value))
    return out


def compile_mandate(req: MandateCreate) -> Mandate:
    text = req.intent.strip()
    low = text.lower()
    assumptions: list[str] = []
    now = utcnow()

    # --- payees: brand names → verified VPAs; explicit VPAs are taken verbatim ---
    payees: list[str] = []
    payee_categories: list[str] = []
    for rec in REGISTRY.values():
        if rec.verified and any(re.search(rf"\b{re.escape(a)}\b", low) for a in rec.aliases):
            payees.append(rec.vpa)
            payee_categories.append(rec.category)
    for vpa in re.findall(r"\b[\w.\-]{2,}@[a-z]{2,}\b", low):
        if vpa not in payees:
            payees.append(vpa)
            assumptions.append(f"Payee {vpa} taken verbatim from your instruction.")

    # --- purpose / categories ---
    for cat, words in CATEGORY_KEYWORDS.items():
        if any(re.search(rf"\b{re.escape(w)}", low) for w in words) and cat not in payee_categories:
            payee_categories.append(cat)
    if not payee_categories:
        payee_categories = ["general"]
        assumptions.append("No category recognised — only the named payees are allowed.")
    purpose = payee_categories[0].replace("_", " ")

    # --- item scope ("only food items") ---
    item_categories: list[str] = []
    m = re.search(r"\bonly\s+([a-z ]+?)(?:\s+items?|\s+products?|[,.]|$)", low)
    if m:
        phrase = m.group(1)
        for cat, words in ITEM_TAXONOMY.items():
            if cat in phrase or any(re.search(rf"\b{re.escape(w)}", phrase) for w in words):
                item_categories.append(cat)
        if "grocer" in phrase:
            item_categories.append("food")
    if not item_categories and "groceries" in payee_categories:
        item_categories = ["food", "household"]
        assumptions.append("Grocery mandate without an explicit item rule → food + household items allowed.")
    item_categories = sorted(set(item_categories))

    # --- amounts ---
    amounts = _amounts(text)
    per_txn = None
    pt = re.search(r"(?:per|each|every)\s+(?:order|txn|transaction|payment)", low)
    if pt and amounts:
        # the amount closest before the "per order" phrase is the per-txn cap
        before = [a for a in amounts if a[0] < pt.start()] or amounts
        per_txn = before[-1][1]
        others = [a for a in amounts if a[1] != per_txn]
        max_amount = others[0][1] if others else per_txn
    elif amounts:
        max_amount = max(a[1] for a in amounts)
    else:
        max_amount = 1000.0
        assumptions.append("No amount stated → conservative default budget of ₹1,000.")
    if per_txn is None:
        per_txn = max_amount
        assumptions.append(f"No per-payment cap stated → each payment may use the full budget ({inr(max_amount)}).")

    # --- validity window ---
    if "today" in low:
        expiry = now.replace(hour=23, minute=59, second=59) if now.hour < 23 else now + timedelta(hours=1)
        window = "today"
    elif "tomorrow" in low:
        expiry, window = now + timedelta(days=2), "until tomorrow"
    elif "this month" in low or "monthly" in low:
        expiry, window = now + timedelta(days=30), "30 days"
    elif "this week" in low or "weekly" in low or "week" in low:
        expiry, window = now + timedelta(days=7), "7 days"
    else:
        expiry, window = now + timedelta(days=1), "24 hours"
        assumptions.append("No time window stated → mandate expires in 24 hours.")

    # --- frequency ---
    if re.search(r"\b(once|one time|single)\b", low):
        max_txns = 1
    elif m2 := re.search(r"(\d+)\s*(?:orders|payments|times|transactions)", low):
        max_txns = int(m2.group(1))
    else:
        max_txns = 5
        assumptions.append("No frequency stated → at most 5 payments under this mandate.")

    mandate = Mandate(
        mandate_id=new_id("mdt"),
        user_id=req.user_id,
        intent=text,
        purpose=purpose,
        allowed_payees=req.allowed_payees if req.allowed_payees is not None else payees,
        allowed_payee_categories=payee_categories,
        allowed_item_categories=req.allowed_item_categories if req.allowed_item_categories is not None else item_categories,
        max_amount=req.max_amount if req.max_amount is not None else max_amount,
        per_txn_cap=req.per_txn_cap if req.per_txn_cap is not None else per_txn,
        valid_from=iso(now),
        expiry=iso(now + timedelta(hours=req.expiry_hours)) if req.expiry_hours is not None else iso(expiry),
        max_txns=req.max_txns if req.max_txns is not None else max_txns,
        assumptions=assumptions + [f"Valid for {window}."],
        compiled_by="pramaan-rule-compiler/v1",
    )
    return mandate
