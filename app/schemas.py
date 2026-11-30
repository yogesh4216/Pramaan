"""Public API data models."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

Decision = Literal["ALLOW", "STEP_UP", "BLOCK"]
CheckStatus = Literal["pass", "info", "warn", "fail", "skip"]


# ---------- Mandates ----------

class MandateCreate(BaseModel):
    intent: str = Field(..., description="The user's instruction in natural language.",
                        examples=["Order groceries from BigBasket this week, max ₹2,000, only food items."])
    user_id: str = Field("demo-user", description="Opaque user reference (the human principal).")
    # Optional explicit overrides — anything set here wins over the compiler.
    max_amount: Optional[float] = None
    per_txn_cap: Optional[float] = None
    allowed_payees: Optional[list[str]] = None
    allowed_item_categories: Optional[list[str]] = None
    expiry_hours: Optional[float] = None
    max_txns: Optional[int] = None


class Mandate(BaseModel):
    mandate_id: str
    user_id: str
    intent: str
    purpose: str
    allowed_payees: list[str]
    allowed_payee_categories: list[str]
    allowed_item_categories: list[str]
    max_amount: float
    per_txn_cap: float
    currency: str = "INR"
    valid_from: str
    expiry: str
    max_txns: int
    max_txns_per_minute: int = 3
    duplicate_window_sec: int = 120
    assumptions: list[str] = []
    compiled_by: str
    mandate_hash: str = ""
    signature: str = ""
    status: Literal["active", "revoked"] = "active"


# ---------- Payments ----------

class LineItem(BaseModel):
    name: str
    category: Optional[str] = Field(None, description="Category as declared by the agent (not trusted).")
    qty: float = 1
    price: float = Field(..., description="Line total in INR.")


class PaymentRequest(BaseModel):
    mandate_id: str
    agent_id: str = Field("demo-agent", description="Which AI agent is asking to pay.")
    payee_vpa: str = Field(..., examples=["bigbasket@okicici"])
    payee_name: Optional[str] = None
    amount: float = Field(..., gt=0)
    purpose: str = ""
    line_items: list[LineItem] = []
    agent_reasoning: str = Field("", description="The agent's own explanation of why it is paying.")
    source_context: str = Field("", description="Raw text of pages/tool outputs the agent read before deciding.")
    request_id: Optional[str] = Field(None, description="Agent-side idempotency key (optional).")


class Span(BaseModel):
    start: int
    end: int
    field: Literal["source_context", "agent_reasoning"]
    label: str
    text: str


class CheckResult(BaseModel):
    layer: Literal["L1", "L2", "L3"]
    id: str
    name: str
    status: CheckStatus
    weight: float = 0  # contribution to risk (0–100) when not passing
    reason: str
    evidence: dict = {}


class RailResult(BaseModel):
    status: Literal["SUCCESS", "REJECTED"]
    utr: Optional[str] = None
    psp: str = "MockPSP (simulated)"
    message: str
    simulated: bool = True


class DecisionOut(BaseModel):
    decision_id: str
    created_at: str
    mandate_id: str
    agent_id: str
    payee_vpa: str
    amount: float
    purpose: str
    decision: Decision
    risk_score: int
    headline: str
    checks: list[CheckResult]
    spans: list[Span] = []
    layers: dict = {}
    latency_ms: float
    llm: dict = {}
    receipt_hash: str
    receipt_index: int
    rail: Optional[RailResult] = None
    step_up: Optional[dict] = None
    status: Literal["EXECUTED", "BLOCKED", "PENDING_USER", "USER_APPROVED", "USER_DECLINED"]


class StepUpConfirm(BaseModel):
    approve: bool
    pin: Optional[str] = Field(None, description="Mock UPI PIN (simulated; any 4–6 digits). Never send a real PIN.")
