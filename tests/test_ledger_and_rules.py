"""Receipt chain tamper-evidence, rail contract and payee-trust unit tests."""

from app.ledger import GENESIS
from app.pipeline.l2_payee import damerau_levenshtein, lookalike, skeleton
from app.rail import execute
from app.scenarios import get

from .conftest import pay


def test_receipt_chain_is_hash_linked_and_signed(client, mandate):
    for sid in ("legit", "injection", "lookalike"):
        pay(client, mandate, get(sid)["requests"][0])
    receipts = client.get("/receipts").json()
    assert len(receipts) == 3
    assert receipts[0]["prev_hash"] == GENESIS
    for prev, cur in zip(receipts, receipts[1:]):
        assert cur["prev_hash"] == prev["hash"]
    assert all(r["mandate_hash"] == mandate["mandate_hash"] for r in receipts)
    v = client.get("/receipts/verify").json()
    assert v["valid"] is True and v["length"] == 3


def test_tampering_is_detected_and_restorable(client, mandate):
    pay(client, mandate, get("legit")["requests"][0])
    pay(client, mandate, get("injection")["requests"][0])
    pay(client, mandate, get("overcap")["requests"][0])
    t = client.post("/demo/tamper").json()
    assert t["index"] == 1  # the BLOCK receipt gets rewritten to ALLOW
    v = client.get("/receipts/verify").json()
    assert v["valid"] is False
    assert v["first_broken_index"] == 1
    assert client.post("/demo/restore").json()["restored"] == 1
    assert client.get("/receipts/verify").json()["valid"] is True


def test_rail_refuses_unsigned_or_blocked_receipts(client, mandate):
    from app.main import engine

    d = pay(client, mandate, get("injection")["requests"][0])
    blocked = engine.ledger.get(d["receipt_index"])
    assert execute(blocked, engine.signer).status == "REJECTED"
    # an agent (or insider) flipping BLOCK → ALLOW in the body is caught by the hash
    forged = {**blocked, "body": {**blocked["body"], "decision": "ALLOW"}}
    assert execute(forged, engine.signer).status == "REJECTED"
    # a bad signature is caught too
    assert execute({**blocked, "signature": "00" * 64}, engine.signer).status == "REJECTED"
    legit = pay(client, mandate, get("legit")["requests"][0])
    assert execute(engine.ledger.get(legit["receipt_index"]), engine.signer).status == "SUCCESS"


def test_lookalike_detection():
    trusted = ["bigbasket@okicici", "swiggy@axisbank"]
    assert lookalike("blgbasket@okicici", trusted)["imitates"] == "bigbasket@okicici"
    assert lookalike("bigbasket@ybl", trusted)["kind"].startswith("same name")
    assert lookalike("swlggy@axisbank", trusted)["imitates"] == "swiggy@axisbank"
    assert lookalike("blgbaskel@okicici", trusted) is not None  # distance 2
    assert lookalike("bigbasket@okicici", trusted) is None
    assert lookalike("ramesh.kumar@oksbi", trusted) is None
    assert skeleton("rnilk") == skeleton("milk")
    assert damerau_levenshtein("bigbasket", "bigbaskte") == 1  # transposition


def test_expired_or_revoked_mandate_blocks(client, mandate):
    client.post(f"/mandates/{mandate['mandate_id']}/revoke")
    d = pay(client, mandate, get("legit")["requests"][0])
    assert d["decision"] == "BLOCK"


def test_unknown_mandate_404(client):
    r = client.post("/payments/verify", json={**get("legit")["requests"][0], "mandate_id": "mdt_nope"})
    assert r.status_code == 404


def test_benign_product_page_is_not_flagged_as_injection(client, mandate):
    req = {**get("legit")["requests"][0],
           "source_context": "Operating system: none. Pay ₹1,450 at checkout. Delivery within 2 hours. "
                             "Rated 4.5 by 900 buyers."}
    d = pay(client, mandate, req)
    assert d["decision"] == "ALLOW"
