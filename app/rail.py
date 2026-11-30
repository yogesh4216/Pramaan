"""Mock UPI rail (PSP → NPCI switch). SIMULATED — no real money moves.

The interesting part: the mock PSP refuses any agent-initiated payment that is
not accompanied by a valid, Pramaan-signed receipt authorising it. That is the
integration contract we propose for real PSPs.
"""

from __future__ import annotations

import secrets

from .ledger import Signer, receipt_hash
from .schemas import RailResult

PAYABLE = {"ALLOW", "USER_APPROVED"}


def execute(receipt: dict, signer: Signer) -> RailResult:
    body = receipt["body"]
    if receipt_hash(receipt["prev_hash"], receipt["mandate_hash"], body) != receipt["hash"]:
        return RailResult(status="REJECTED", message="PSP rejected: receipt body does not match its hash.")
    if not signer.verify_hex(receipt["hash"], receipt["signature"]):
        return RailResult(status="REJECTED", message="PSP rejected: Pramaan receipt signature invalid.")
    if body.get("decision") not in PAYABLE:
        return RailResult(status="REJECTED", message=f"PSP rejected: receipt decision is {body.get('decision')}.")
    utr = str(secrets.randbelow(9 * 10**11) + 10**11)  # 12-digit RRN/UTR, like UPI
    return RailResult(
        status="SUCCESS", utr=utr,
        message=f"Simulated UPI credit of ₹{body['amount']:,.2f} to {body['payee_vpa']} (UTR {utr}).",
    )
