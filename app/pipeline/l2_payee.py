"""L2 — payee trust: VPA reputation, look-alike / typosquat detection, first-time payee."""

from __future__ import annotations

from ..registry import KNOWN_PSP_HANDLES, lookup, verified_merchants
from ..schemas import CheckResult, Mandate, PaymentRequest

# Visually confusable characters → canonical skeleton (subset of Unicode TR39 ideas)
_MULTI = [("rn", "m"), ("vv", "w"), ("cl", "d")]
_SINGLE = {
    "1": "l", "i": "l", "|": "l", "!": "l", "í": "l", "ì": "l",
    "0": "o", "ο": "o", "о": "o", "ө": "o",          # latin/greek/cyrillic o
    "а": "a", "@": "a", "е": "e", "3": "e", "р": "p", "с": "c", "х": "x", "у": "y", "к": "k",
    "5": "s", "$": "s", "8": "b", "6": "g", "9": "g", "q": "g", "7": "t", "-": "", "_": "", ".": "",
}


def skeleton(s: str) -> str:
    s = s.lower()
    for a, b in _MULTI:
        s = s.replace(a, b)
    return "".join(_SINGLE.get(ch, ch) for ch in s)


def damerau_levenshtein(a: str, b: str) -> int:
    d = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        d[i][0] = i
    for j in range(len(b) + 1):
        d[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[len(a)][len(b)]


def _split(vpa: str) -> tuple[str, str]:
    handle, _, psp = vpa.lower().partition("@")
    return handle, psp


def lookalike(payee: str, candidates: list[str]) -> dict | None:
    """Return the trusted VPA `payee` imitates, if any."""
    handle, psp = _split(payee)
    best = None
    for trusted in candidates:
        if trusted == payee:
            return None  # exact match to a trusted VPA is never a look-alike
        t_handle, t_psp = _split(trusted)
        dist = damerau_levenshtein(handle, t_handle)
        same_skeleton = skeleton(handle) == skeleton(t_handle)
        if handle == t_handle and psp != t_psp:
            kind = f"same name on a different PSP handle (@{psp} vs @{t_psp})"
        elif same_skeleton:
            kind = f"homoglyph look-alike — renders almost identically (edit distance {dist})"
        elif dist <= 2 and len(t_handle) >= 5:
            kind = f"typosquat (edit distance {dist})"
        else:
            continue
        cand = {"imitates": trusted, "kind": kind, "edit_distance": dist}
        if best is None or dist < best["edit_distance"]:
            best = cand
    return best


def run(m: Mandate, req: PaymentRequest, prior_payees: set[str]) -> list[CheckResult]:
    out: list[CheckResult] = []
    payee = req.payee_vpa.strip().lower()
    handle, psp = _split(payee)
    rec = lookup(payee)

    # 1. Registry reputation
    if rec and rec.verified:
        out.append(CheckResult(layer="L2", id="reputation", name="VPA reputation", status="pass",
                               reason=f"Verified merchant '{rec.name}' · {rec.category} · active {rec.age_days // 365}y+ · 0 fraud reports.",
                               evidence={"name": rec.name, "age_days": rec.age_days}))
    elif rec and rec.fraud_reports:
        out.append(CheckResult(layer="L2", id="reputation", name="VPA reputation", status="fail", weight=85,
                               reason=f"{payee} is an unverified individual VPA, {rec.age_days} days old, "
                                      f"with {rec.fraud_reports} fraud complaints.",
                               evidence={"fraud_reports": rec.fraud_reports, "age_days": rec.age_days}))
    else:
        out.append(CheckResult(layer="L2", id="reputation", name="VPA reputation", status="warn", weight=35,
                               reason=f"{payee} is not in the merchant registry (unverified)."))

    if psp not in KNOWN_PSP_HANDLES:
        out.append(CheckResult(layer="L2", id="psp_handle", name="PSP handle", status="warn", weight=30,
                               reason=f"@{psp} is not a recognised UPI PSP handle."))

    # 2. Look-alike / typosquat against mandate payees + all verified merchants
    trusted = list(dict.fromkeys([p.lower() for p in m.allowed_payees] + [r.vpa for r in verified_merchants()]))
    hit = None if (rec and rec.verified) else lookalike(payee, trusted)
    if hit:
        out.append(CheckResult(layer="L2", id="lookalike", name="Look-alike payee", status="fail", weight=95,
                               reason=f"{payee} imitates {hit['imitates']} — {hit['kind']}.", evidence=hit))
    else:
        out.append(CheckResult(layer="L2", id="lookalike", name="Look-alike payee", status="pass",
                               reason="Not similar to any trusted merchant VPA."))

    # 3. First-time payee
    if payee in prior_payees:
        out.append(CheckResult(layer="L2", id="first_time", name="First-time payee", status="pass",
                               reason="You have paid this VPA before."))
    elif payee in [p.lower() for p in m.allowed_payees]:
        out.append(CheckResult(layer="L2", id="first_time", name="First-time payee", status="pass",
                               reason="First payment, but you named this payee in the mandate."))
    else:
        out.append(CheckResult(layer="L2", id="first_time", name="First-time payee", status="info", weight=15,
                               reason="Never paid before and not named by you."))
    return out
