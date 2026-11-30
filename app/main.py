"""Pramaan REST API + dashboard."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, scenarios
from .engine import Engine
from .pipeline.llm_judge import MODEL, llm_enabled
from .schemas import DecisionOut, Mandate, MandateCreate, PaymentRequest, StepUpConfirm

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

DEMO_MODE = os.getenv("PRAMAAN_DEMO_MODE", "1") != "0"
STATIC = Path(__file__).parent / "static"

app = FastAPI(
    title="Pramaan — intent firewall for AI-agent UPI payments",
    version=__version__,
    description="Verify every agent-initiated UPI payment against what the human actually authorised. "
                "All payment rails here are SIMULATED.",
)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
engine = Engine()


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
        "demo_mode": DEMO_MODE,
        "rail": "simulated",
    }


@app.get("/keys/public", tags=["receipts"])
def public_key():
    return {"alg": "Ed25519", "key_id": engine.signer.key_id, "public_key_b64": engine.signer.public_key_b64}


# ---------------- mandates ----------------

@app.post("/mandates", response_model=Mandate, tags=["mandates"])
def create_mandate(body: MandateCreate):
    if not body.intent.strip():
        raise HTTPException(422, "intent must not be empty")
    return engine.create_mandate(body)


@app.get("/mandates/{mandate_id}", response_model=Mandate, tags=["mandates"])
def get_mandate(mandate_id: str):
    m = engine.store.mandates.get(mandate_id)
    if not m:
        raise HTTPException(404, "mandate not found")
    return m


@app.post("/mandates/{mandate_id}/revoke", response_model=Mandate, tags=["mandates"])
def revoke_mandate(mandate_id: str):
    m = engine.store.mandates.get(mandate_id)
    if not m:
        raise HTTPException(404, "mandate not found")
    m.status = "revoked"
    return m


# ---------------- payments ----------------

@app.post("/payments/verify", response_model=DecisionOut, tags=["payments"])
def verify_payment(body: PaymentRequest):
    try:
        return engine.verify(body)
    except KeyError:
        raise HTTPException(404, f"mandate {body.mandate_id} not found")


@app.post("/payments/{decision_id}/confirm", response_model=DecisionOut, tags=["payments"])
def confirm_step_up(decision_id: str, body: StepUpConfirm):
    if body.approve and not (body.pin and re.fullmatch(r"\d{4,6}", body.pin)):
        raise HTTPException(422, "mock UPI PIN must be 4–6 digits")
    try:
        return engine.confirm(decision_id, body.approve)
    except KeyError:
        raise HTTPException(404, "decision not found")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/decisions", response_model=list[DecisionOut], tags=["payments"])
def list_decisions(limit: int = 50):
    return engine.store.recent(limit)


@app.get("/decisions/{decision_id}/request", response_model=PaymentRequest, tags=["payments"])
def decision_request(decision_id: str):
    """The exact agent request a decision was made on (for audit / replay)."""
    req = engine.store.requests.get(decision_id)
    if req is None:
        raise HTTPException(404, "decision not found")
    return req


@app.get("/stats", tags=["payments"])
def stats():
    return engine.stats()


# ---------------- receipts ----------------

@app.get("/receipts", tags=["receipts"])
def list_receipts():
    return engine.ledger.all()


@app.get("/receipts/verify", tags=["receipts"])
def verify_receipts():
    return engine.ledger.verify()


# ---------------- demo helpers ----------------

def _demo_only():
    if not DEMO_MODE:
        raise HTTPException(403, "demo endpoints disabled (PRAMAAN_DEMO_MODE=0)")


@app.get("/demo/scenarios", tags=["demo"])
def list_scenarios():
    return {"intent": scenarios.DEMO_INTENT, "scenarios": scenarios.SCENARIOS}


@app.post("/demo/reset", tags=["demo"])
def demo_reset():
    _demo_only()
    engine.reset()
    return {"ok": True}


@app.post("/demo/tamper", tags=["demo"])
def demo_tamper(index: int | None = None):
    """Simulate an insider silently editing a stored receipt (e.g. turning a BLOCK into an ALLOW)."""
    _demo_only()
    res = engine.ledger.tamper(index)
    if res is None:
        raise HTTPException(409, "no receipts to tamper with yet")
    return res


@app.post("/demo/restore", tags=["demo"])
def demo_restore():
    _demo_only()
    return {"restored": engine.ledger.restore()}


# ---------------- dashboard ----------------

@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
