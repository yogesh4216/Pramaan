"""Pramaan REST API + dashboard."""

from __future__ import annotations

import hmac
import logging
import os
import re
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, scenarios
from .engine import Engine
from .pipeline.llm_judge import MODEL, llm_enabled
from .schemas import DecisionOut, Mandate, MandateCreate, PaymentRequest, StepUpConfirm

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

STATIC = Path(__file__).parent / "static"

app = FastAPI(
    title="Pramaan — intent firewall for AI-agent UPI payments",
    version=__version__,
    description="Verify every agent-initiated UPI payment against what the human actually authorised. "
                "All payment rails here are SIMULATED.",
)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
engine = Engine()


# ---------------- auth ----------------
# Read per request so operators (and tests) can change them without code edits.

def _demo_mode() -> bool:
    return os.getenv("PRAMAAN_DEMO_MODE", "1") != "0"


def _api_keys() -> list[str]:
    return [k.strip() for k in os.getenv("PRAMAAN_API_KEYS", "").split(",") if k.strip()]


def _matches(supplied: str | None, secret: str) -> bool:
    return bool(supplied) and hmac.compare_digest(supplied.encode(), secret.encode())


def require_api_key(authorization: str | None = Header(None), x_api_key: str | None = Header(None)) -> None:
    """If PRAMAAN_API_KEYS is set, every data endpoint needs `Authorization: Bearer <key>`
    or `X-API-Key: <key>`. Off by default so the public demo stays clickable."""
    keys = _api_keys()
    if not keys:
        return
    supplied = x_api_key
    if not supplied and authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
    if not any(_matches(supplied, k) for k in keys):
        raise HTTPException(401, "api_key_required", headers={"WWW-Authenticate": "Bearer"})


def require_demo_token(x_demo_token: str | None = Header(None)) -> None:
    """Reset/tamper/restore: disabled with PRAMAAN_DEMO_MODE=0, and gated by
    PRAMAAN_DEMO_TOKEN when set (so a public demo URL can't be wiped mid-judging)."""
    if not _demo_mode():
        raise HTTPException(403, "demo endpoints disabled (PRAMAAN_DEMO_MODE=0)")
    token = os.getenv("PRAMAAN_DEMO_TOKEN", "").strip()
    if token and not _matches(x_demo_token, token):
        raise HTTPException(401, "demo_token_required")


AUTH = [Depends(require_api_key)]
DEMO = [Depends(require_api_key), Depends(require_demo_token)]


# ---------------- infra ----------------

@app.get("/health", tags=["infra"])
def health():
    return {"ok": True, "version": __version__}


@app.get("/config", tags=["infra"])
def config():
    return {
        "version": __version__,
        "llm_enabled": llm_enabled(),
        "llm_model": MODEL if llm_enabled() else None,
        "signing_key_id": engine.signer.key_id,
        "signing_key_ephemeral": engine.signer.ephemeral,
        "demo_mode": _demo_mode(),
        "api_key_required": bool(_api_keys()),
        "demo_token_required": bool(os.getenv("PRAMAAN_DEMO_TOKEN", "").strip()),
        "rail": "simulated",
    }


@app.get("/keys/public", tags=["receipts"])
def public_key():
    return {"alg": "Ed25519", "key_id": engine.signer.key_id, "public_key_b64": engine.signer.public_key_b64}


# ---------------- mandates ----------------

@app.post("/mandates", response_model=Mandate, tags=["mandates"], dependencies=AUTH)
def create_mandate(body: MandateCreate):
    if not body.intent.strip():
        raise HTTPException(422, "intent must not be empty")
    return engine.create_mandate(body)


@app.get("/mandates/{mandate_id}", response_model=Mandate, tags=["mandates"], dependencies=AUTH)
def get_mandate(mandate_id: str):
    m = engine.store.mandates.get(mandate_id)
    if not m:
        raise HTTPException(404, "mandate not found")
    return m


@app.post("/mandates/{mandate_id}/revoke", response_model=Mandate, tags=["mandates"], dependencies=AUTH)
def revoke_mandate(mandate_id: str):
    m = engine.store.mandates.get(mandate_id)
    if not m:
        raise HTTPException(404, "mandate not found")
    m.status = "revoked"
    return m


# ---------------- payments ----------------

@app.post("/payments/verify", response_model=DecisionOut, tags=["payments"], dependencies=AUTH)
def verify_payment(body: PaymentRequest):
    try:
        return engine.verify(body)
    except KeyError:
        raise HTTPException(404, f"mandate {body.mandate_id} not found")


@app.post("/payments/{decision_id}/confirm", response_model=DecisionOut, tags=["payments"], dependencies=AUTH)
def confirm_step_up(decision_id: str, body: StepUpConfirm):
    if body.approve and not (body.pin and re.fullmatch(r"\d{4,6}", body.pin)):
        raise HTTPException(422, "mock UPI PIN must be 4–6 digits")
    try:
        return engine.confirm(decision_id, body.approve)
    except KeyError:
        raise HTTPException(404, "decision not found")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/decisions", response_model=list[DecisionOut], tags=["payments"], dependencies=AUTH)
def list_decisions(limit: int = 50):
    return engine.store.recent(limit)


@app.get("/decisions/{decision_id}/request", response_model=PaymentRequest, tags=["payments"], dependencies=AUTH)
def decision_request(decision_id: str):
    """The exact agent request a decision was made on (for audit / replay)."""
    req = engine.store.requests.get(decision_id)
    if req is None:
        raise HTTPException(404, "decision not found")
    return req


@app.get("/stats", tags=["payments"], dependencies=AUTH)
def stats():
    return engine.stats()


# ---------------- receipts ----------------

@app.get("/receipts", tags=["receipts"], dependencies=AUTH)
def list_receipts():
    return engine.ledger.all()


@app.get("/receipts/verify", tags=["receipts"], dependencies=AUTH)
def verify_receipts():
    return engine.ledger.verify()


# ---------------- demo helpers ----------------

@app.get("/demo/scenarios", tags=["demo"])
def list_scenarios():
    return {"intent": scenarios.DEMO_INTENT, "scenarios": scenarios.SCENARIOS}


@app.post("/demo/reset", tags=["demo"], dependencies=DEMO)
def demo_reset():
    engine.reset()
    return {"ok": True}


@app.post("/demo/tamper", tags=["demo"], dependencies=DEMO)
def demo_tamper(index: int | None = None):
    """Simulate an insider silently editing a stored receipt (e.g. turning a BLOCK into an ALLOW)."""
    res = engine.ledger.tamper(index)
    if res is None:
        raise HTTPException(409, "no receipts to tamper with yet")
    return res


@app.post("/demo/restore", tags=["demo"], dependencies=DEMO)
def demo_restore():
    return {"restored": engine.ledger.restore()}


# ---------------- dashboard ----------------

@app.get("/", include_in_schema=False)
def index():
    # always revalidate the page; its asset URLs carry ?v=<version> so a deploy never
    # mixes a cached old page with new JS/CSS
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")
