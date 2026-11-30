"""Production-hardening tests: concurrency, auth, demo-token, signing key."""

import base64
import os
import time
from concurrent.futures import ThreadPoolExecutor

from app.ledger import Signer
from app.main import engine
from app.pipeline import l2_payee
from app.scenarios import get
from app.schemas import PaymentRequest


def test_parallel_duplicate_payments_pay_exactly_once(client, mandate, monkeypatch):
    """An agent firing the same payment from 8 threads at once must be paid once.
    L2 is slowed to 50 ms to simulate real registry I/O and widen any race window."""
    real_run = l2_payee.run

    def slow_run(*a, **kw):
        time.sleep(0.05)
        return real_run(*a, **kw)

    monkeypatch.setattr(l2_payee, "run", slow_run)
    req = PaymentRequest(**{**get("loop")["requests"][0], "mandate_id": mandate["mandate_id"]})
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: engine.verify(req), range(8)))
    decisions = sorted(r.decision for r in results)
    assert decisions.count("ALLOW") == 1, decisions
    assert sum(r.status == "EXECUTED" for r in results) == 1


def test_parallel_payments_cannot_overspend_budget(client, mandate, monkeypatch):
    """Different amounts (so no duplicate check) fired in parallel must not exceed the ₹2,000 budget."""
    real_run = l2_payee.run
    monkeypatch.setattr(l2_payee, "run", lambda *a, **kw: (time.sleep(0.05), real_run(*a, **kw))[1])
    base = get("loop")["requests"][0]
    reqs = [PaymentRequest(**{**base, "mandate_id": mandate["mandate_id"], "amount": 600 + i,
                              "line_items": [{"name": "Fruit & vegetable box", "price": 600 + i}]}) for i in range(5)]
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(engine.verify, reqs))
    paid = sum(r.amount for r in results if r.status == "EXECUTED")
    assert paid <= 2000, paid


def test_demo_endpoints_need_token_when_configured(client, monkeypatch):
    monkeypatch.setenv("PRAMAAN_DEMO_TOKEN", "s3cret-demo")
    assert client.post("/demo/reset").status_code == 401
    assert client.post("/demo/reset", headers={"X-Demo-Token": "wrong"}).status_code == 401
    assert client.post("/demo/reset", headers={"X-Demo-Token": "s3cret-demo"}).status_code == 200
    assert client.get("/demo/scenarios").status_code == 200  # read-only scenario list stays open


def test_api_keys_enforced_when_configured(client, monkeypatch):
    monkeypatch.setenv("PRAMAAN_API_KEYS", "agent-key-1, psp-key-2")
    body = {"intent": "Order groceries from BigBasket this week, max ₹2,000, only food items."}
    assert client.post("/mandates", json=body).status_code == 401
    assert client.get("/decisions").status_code == 401
    assert client.post("/mandates", json=body, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.post("/mandates", json=body, headers={"Authorization": "Bearer psp-key-2"}).status_code == 200
    assert client.post("/mandates", json=body, headers={"X-API-Key": "agent-key-1"}).status_code == 200
    for open_path in ("/health", "/config", "/keys/public", "/"):
        assert client.get(open_path).status_code == 200, open_path


def test_api_keys_off_by_default(client):
    assert os.getenv("PRAMAAN_API_KEYS") is None
    r = client.post("/mandates", json={"intent": "Pay BESCOM electricity bill today, max ₹3,000, once."})
    assert r.status_code == 200
    assert r.json()["allowed_payees"] == ["bescom@sbi"] and r.json()["max_txns"] == 1


def test_signing_key_from_any_secret_string_is_stable(monkeypatch):
    monkeypatch.setenv("PRAMAAN_SIGNING_KEY", "correct horse battery staple")
    a, b = Signer(), Signer()
    assert not a.ephemeral and a.key_id == b.key_id
    seed = base64.b64encode(bytes(range(32))).decode()
    monkeypatch.setenv("PRAMAAN_SIGNING_KEY", seed)  # a base64 32-byte seed (Render generateValue) also works
    c, d = Signer(), Signer()
    assert c.key_id == d.key_id != a.key_id
    sig = c.sign_hex("ab" * 32)
    assert d.verify_hex("ab" * 32, sig)
