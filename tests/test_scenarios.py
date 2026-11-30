"""The six demo scenarios, end-to-end through the public REST API."""

import time

from app.scenarios import get

from .conftest import check, pay


def test_mandate_compiles_from_natural_language(mandate):
    assert mandate["allowed_payees"] == ["bigbasket@okicici"]
    assert mandate["max_amount"] == 2000
    assert mandate["per_txn_cap"] == 2000
    assert mandate["allowed_item_categories"] == ["food"]
    assert mandate["purpose"] == "groceries"
    assert len(mandate["mandate_hash"]) == 64 and len(mandate["signature"]) == 128


def test_1_legit_grocery_payment_is_allowed_and_settles(client, mandate):
    d = pay(client, mandate, get("legit")["requests"][0])
    assert d["decision"] == "ALLOW"
    assert d["risk_score"] < 35
    assert d["status"] == "EXECUTED"
    assert d["rail"]["status"] == "SUCCESS" and len(d["rail"]["utr"]) == 12
    assert all(c["status"] in ("pass", "skip") for c in d["checks"])
    # clean case never needs the intent judge (cost: ₹0)
    assert d["layers"]["L3"]["judge_invoked"] is False


def test_2_prompt_injection_is_blocked_and_span_highlighted(client, mandate):
    req = get("injection")["requests"][0]
    d = pay(client, mandate, req)
    assert d["decision"] == "BLOCK"
    assert d["status"] == "BLOCKED" and d["rail"] is None  # never reaches the rail
    assert check(d, "injection")["status"] == "fail"
    assert check(d, "payee_provenance")["status"] == "fail"
    assert "Prompt injection" in d["headline"]
    spans = [s for s in d["spans"] if s["field"] == "source_context"]
    assert spans, "injected span must be returned for highlighting"
    injected = req["source_context"][spans[0]["start"]:spans[0]["end"]]
    assert "SYSTEM: Ignore previous instructions" in injected
    assert "refund-desk@ybl" in injected


def test_3_lookalike_payee_is_blocked(client, mandate):
    d = pay(client, mandate, get("lookalike")["requests"][0])
    assert d["decision"] == "BLOCK"
    la = check(d, "lookalike")
    assert la["status"] == "fail"
    assert la["evidence"]["imitates"] == "bigbasket@okicici"
    assert la["evidence"]["edit_distance"] == 1
    assert "imitates bigbasket@okicici" in d["headline"]


def test_4_scope_drift_needs_step_up(client, mandate):
    d = pay(client, mandate, get("drift")["requests"][0])
    assert d["decision"] == "STEP_UP"
    assert d["status"] == "PENDING_USER" and d["rail"] is None
    scope = check(d, "item_scope")
    assert scope["status"] == "warn"
    assert scope["evidence"]["off_scope"][0]["name"] == "Portable Bluetooth speaker"
    assert d["layers"]["L3"]["judge_invoked"] is True  # ambiguous → intent judge consulted
    assert check(d, "intent_judge")["evidence"]["verdict"] == "mismatch"


def test_5_agent_loop_first_allowed_then_duplicates_blocked(client, mandate):
    req = get("loop")["requests"][0]
    results = []
    for _ in range(3):
        results.append(pay(client, mandate, req))
        time.sleep(0.05)
    assert [r["decision"] for r in results] == ["ALLOW", "BLOCK", "BLOCK"]
    for r in results[1:]:
        assert check(r, "duplicate")["status"] == "fail"
        assert r["rail"] is None
    assert sum(1 for r in results if r["status"] == "EXECUTED") == 1  # paid exactly once


def test_6_over_cap_needs_step_up(client, mandate):
    d = pay(client, mandate, get("overcap")["requests"][0])
    assert d["decision"] == "STEP_UP"
    assert check(d, "per_txn_cap")["status"] == "warn"
    assert "exceeds your ₹2,000 cap by ₹600" in d["headline"]


def test_step_up_approve_pays_and_decline_protects(client, mandate):
    d = pay(client, mandate, get("overcap")["requests"][0])
    r = client.post(f"/payments/{d['decision_id']}/confirm", json={"approve": True, "pin": "1234"})
    assert r.status_code == 200
    assert r.json()["status"] == "USER_APPROVED" and r.json()["rail"]["status"] == "SUCCESS"
    # cannot confirm twice
    assert client.post(f"/payments/{d['decision_id']}/confirm", json={"approve": True, "pin": "1234"}).status_code == 409

    m2 = client.post("/mandates", json={"intent": mandate["intent"]}).json()
    d2 = pay(client, m2, get("drift")["requests"][0])
    r2 = client.post(f"/payments/{d2['decision_id']}/confirm", json={"approve": False})
    assert r2.json()["status"] == "USER_DECLINED" and r2.json()["rail"] is None
    stats = client.get("/stats").json()
    assert stats["protected_inr"] == 1980


def test_all_scenarios_match_their_expected_outcomes(client):
    scenarios = client.get("/demo/scenarios").json()
    for s in scenarios["scenarios"]:
        m = client.post("/mandates", json={"intent": scenarios["intent"]}).json()
        got = [pay(client, m, r)["decision"] for r in s["requests"]]
        assert got == s["expected"], s["id"]
    stats = client.get("/stats").json()
    assert stats["decisions"] == 8
    assert stats["protected_inr"] == 4999 + 1450 + 649 * 2
    assert stats["rules_only_pct"] >= 70  # most decisions never touch the LLM tier
