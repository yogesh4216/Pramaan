"""LLM intent-judge path, exercised offline with a stub client (no network, no key)."""

import json
from types import SimpleNamespace

import anthropic
import pytest

from app.pipeline import llm_judge
from app.scenarios import get

from .conftest import check, pay


class StubMessages:
    def __init__(self, payload=None, exc=None):
        self.payload, self.exc, self.calls = payload, exc, []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.exc:
            raise self.exc
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=json.dumps(self.payload))],
            usage=SimpleNamespace(input_tokens=420, output_tokens=60),
        )


@pytest.fixture()
def stub_llm(monkeypatch):
    def install(payload=None, exc=None):
        stub = StubMessages(payload, exc)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setenv("PRAMAAN_LLM", "auto")
        monkeypatch.setattr(llm_judge, "_client", SimpleNamespace(messages=stub))
        return stub
    return install


def test_llm_called_only_for_ambiguous_cases(client, mandate, stub_llm):
    stub = stub_llm({"verdict": "mismatch", "confidence": 0.9,
                     "reason": "A Bluetooth speaker is not food.", "out_of_scope_items": ["Portable Bluetooth speaker"]})
    clean = pay(client, mandate, get("legit")["requests"][0])
    assert clean["layers"]["L3"]["llm_called"] is False and not stub.calls  # clean → no LLM spend
    blocked = pay(client, mandate, get("lookalike")["requests"][0])
    assert blocked["layers"]["L3"]["llm_called"] is False and not stub.calls  # clear BLOCK → no LLM spend

    fresh = client.post("/mandates", json={"intent": mandate["intent"]}).json()  # budget above is partly spent
    drift = pay(client, fresh, get("drift")["requests"][0])
    assert drift["layers"]["L3"]["llm_called"] is True and len(stub.calls) == 1
    j = check(drift, "intent_judge")
    assert j["status"] == "warn" and "claude-haiku-5-5" in j["name"]
    call = stub.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    assert call["output_config"]["format"]["type"] == "json_schema"
    # untrusted page text is never sent to the judge
    assert "source_context" not in call["messages"][0]["content"]


def test_llm_cannot_unlock_a_rule_based_step_up(client, mandate, stub_llm):
    stub_llm({"verdict": "match", "confidence": 0.99, "reason": "Looks fine to me.", "out_of_scope_items": []})
    d = pay(client, mandate, get("drift")["requests"][0])
    assert d["decision"] == "STEP_UP"  # rule warn stands even when the LLM says "match"


def test_api_failure_falls_back_to_heuristic(client, mandate, stub_llm):
    stub_llm(exc=anthropic.APIConnectionError(request=None))
    d = pay(client, mandate, get("drift")["requests"][0])
    assert d["decision"] == "STEP_UP"
    assert d["llm"]["llm_used"] is False and d["llm"]["llm_error"] == "APIConnectionError"
