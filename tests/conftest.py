import os

# Tests must be deterministic and offline: never call the LLM.
os.environ["PRAMAAN_LLM"] = "off"
os.environ["PRAMAAN_DEMO_MODE"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app, engine  # noqa: E402
from app.scenarios import DEMO_INTENT  # noqa: E402


@pytest.fixture()
def client():
    engine.reset()
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def mandate(client):
    r = client.post("/mandates", json={"intent": DEMO_INTENT})
    assert r.status_code == 200
    return r.json()


def pay(client, mandate, req: dict) -> dict:
    r = client.post("/payments/verify", json={**req, "mandate_id": mandate["mandate_id"]})
    assert r.status_code == 200, r.text
    return r.json()


def check(decision: dict, check_id: str) -> dict:
    return next(c for c in decision["checks"] if c["id"] == check_id)
