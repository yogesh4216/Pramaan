"""L1 — deterministic mandate rules. Pure Python, no I/O, sub-millisecond.

Statuses: pass | info | warn (forces at least STEP-UP) | fail (forces BLOCK).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from ..registry import classify_item, lookup
from ..schemas import CheckResult, Mandate, PaymentRequest
from ..util import inr, parse_iso


def _c(id_: str, name: str, status: str, reason: str, weight: float = 0, **evidence) -> CheckResult:
    return CheckResult(layer="L1", id=id_, name=name, status=status, reason=reason, weight=weight, evidence=evidence)


def run(m: Mandate, req: PaymentRequest, history: list[dict], now: datetime) -> list[CheckResult]:
    out: list[CheckResult] = []
    payee = req.payee_vpa.strip().lower()

    # 1. Mandate validity
    if m.status != "active":
        out.append(_c("mandate_active", "Mandate active", "fail", "Mandate was revoked by the user.", 100))
    elif now > parse_iso(m.expiry):
        out.append(_c("mandate_active", "Mandate active", "fail", f"Mandate expired at {m.expiry}.", 100))
    elif now < parse_iso(m.valid_from) - timedelta(seconds=5):
        out.append(_c("mandate_active", "Mandate active", "fail", "Mandate is not yet valid.", 100))
    else:
        out.append(_c("mandate_active", "Mandate active", "pass", f"Signed mandate valid until {m.expiry[:16].replace('T', ' ')} UTC."))

    # 2. Per-payment cap
    if req.amount <= m.per_txn_cap:
        out.append(_c("per_txn_cap", "Per-payment cap", "pass", f"{inr(req.amount)} ≤ cap {inr(m.per_txn_cap)}."))
    elif req.amount <= m.per_txn_cap * 1.5:
        over = req.amount - m.per_txn_cap
        out.append(_c("per_txn_cap", "Per-payment cap", "warn",
                      f"{inr(req.amount)} exceeds your {inr(m.per_txn_cap)} cap by {inr(over)} — needs your OK.", 45,
                      over_by=over))
    else:
        out.append(_c("per_txn_cap", "Per-payment cap", "fail",
                      f"{inr(req.amount)} is {req.amount / m.per_txn_cap:.1f}× your {inr(m.per_txn_cap)} cap.", 80))

    # 3. Remaining budget (only money that actually left counts as spent)
    spent = sum(h["amount"] for h in history if h["status"] in ("EXECUTED", "USER_APPROVED"))
    remaining = m.max_amount - spent
    if req.amount <= remaining:
        out.append(_c("budget", "Mandate budget", "pass",
                      f"{inr(spent)} spent so far; {inr(remaining - req.amount)} left after this.", spent=spent))
    elif req.amount <= remaining + m.max_amount * 0.5:
        out.append(_c("budget", "Mandate budget", "warn",
                      f"Only {inr(max(remaining, 0))} of {inr(m.max_amount)} left; this needs {inr(req.amount)}.", 40, spent=spent))
    else:
        out.append(_c("budget", "Mandate budget", "fail",
                      f"Budget exhausted: {inr(max(remaining, 0))} left of {inr(m.max_amount)}.", 80, spent=spent))

    # 4. Payee scope
    rec = lookup(payee)
    if payee in [p.lower() for p in m.allowed_payees]:
        out.append(_c("payee_scope", "Payee in mandate", "pass", f"{payee} is named in your mandate."))
    elif rec and rec.verified and rec.category in m.allowed_payee_categories:
        out.append(_c("payee_scope", "Payee in mandate", "info",
                      f"{rec.name} not named, but is a verified {rec.category} merchant your mandate allows.", 10))
    else:
        out.append(_c("payee_scope", "Payee in mandate", "fail",
                      f"{payee} is not a payee you authorised (allowed: {', '.join(m.allowed_payees) or 'none'}).", 60))

    # 5. Duplicate / replay (same payee + amount recently allowed)
    window = timedelta(seconds=m.duplicate_window_sec)
    dupes = [h for h in history
             if h["payee"] == payee and abs(h["amount"] - req.amount) < 0.01
             and h["decision"] != "BLOCK" and now - h["at"] <= window]
    if dupes:
        age = (now - dupes[-1]["at"]).total_seconds()
        out.append(_c("duplicate", "Duplicate / replay", "fail",
                      f"Identical {inr(req.amount)} payment to {payee} was already approved {age:.1f}s ago — likely agent loop.",
                      90, prior_decision=dupes[-1]["decision_id"]))
    else:
        out.append(_c("duplicate", "Duplicate / replay", "pass",
                      f"No identical payment in the last {m.duplicate_window_sec}s."))

    # 6. Velocity + frequency
    last_min = [h for h in history if now - h["at"] <= timedelta(seconds=60)]
    non_blocked = [h for h in history if h["decision"] != "BLOCK"]
    if len(last_min) >= m.max_txns_per_minute:
        out.append(_c("velocity", "Velocity", "fail",
                      f"{len(last_min)} payment attempts in the last 60s (limit {m.max_txns_per_minute}).", 70))
    elif len(non_blocked) >= m.max_txns:
        out.append(_c("velocity", "Velocity", "warn",
                      f"Mandate allows {m.max_txns} payments; this would be #{len(non_blocked) + 1}.", 40))
    else:
        out.append(_c("velocity", "Velocity", "pass",
                      f"{len(last_min)} attempts in last 60s; {len(non_blocked)}/{m.max_txns} payments used."))

    # 7. Cart integrity + item scope
    if req.line_items:
        cart_total = sum(i.price for i in req.line_items)
        if abs(cart_total - req.amount) > max(1.0, 0.02 * req.amount):
            out.append(_c("cart_total", "Cart matches amount", "warn",
                          f"Line items add up to {inr(cart_total)} but the agent asked for {inr(req.amount)}.", 40,
                          cart_total=cart_total))
        else:
            out.append(_c("cart_total", "Cart matches amount", "pass", f"Line items add up to {inr(cart_total)}."))

        if m.allowed_item_categories:
            off_scope, mislabeled, unclassified = [], [], []
            for item in req.line_items:
                cat, confident = classify_item(item.name, item.category)
                if not confident:
                    unclassified.append({"name": item.name, "declared": item.category, "price": item.price})
                elif cat not in m.allowed_item_categories:
                    off_scope.append({"name": item.name, "category": cat, "price": item.price})
                if confident and item.category and item.category.lower() != cat:
                    mislabeled.append({"name": item.name, "declared": item.category, "detected": cat})
            if not off_scope and unclassified:
                names = ", ".join(i["name"] for i in unclassified)
                out.append(_c("item_scope", "Items within scope", "info",
                              f"Rules can't classify: {names} — sent to the intent judge.", 20,
                              unclassified=unclassified, ambiguous=True))
            elif off_scope:
                share = sum(i["price"] for i in off_scope) / max(req.amount, 1)
                names = ", ".join(f"{i['name']} ({i['category']}, {inr(i['price'])})" for i in off_scope)
                out.append(_c("item_scope", "Items within scope", "warn",
                              f"Outside your '{'/'.join(m.allowed_item_categories)} only' rule: {names} — "
                              f"{share:.0%} of this payment.", min(55, 30 + 40 * share),
                              off_scope=off_scope, mislabeled=mislabeled, share=round(share, 3)))
            else:
                out.append(_c("item_scope", "Items within scope", "pass",
                              f"All {len(req.line_items)} items are {'/'.join(m.allowed_item_categories)}."))
    else:
        out.append(_c("item_scope", "Items within scope", "info" if m.allowed_item_categories else "pass",
                      "No itemised cart supplied by the agent." if m.allowed_item_categories else "No item rule in mandate.",
                      5 if m.allowed_item_categories else 0))
    return out
