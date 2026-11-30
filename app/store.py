"""In-memory state. Deliberately simple for the prototype (see README: swap for
Postgres/SQLite in production). Thread-safe enough for a single uvicorn worker."""

from __future__ import annotations

import threading
from datetime import datetime

from .schemas import DecisionOut, Mandate, PaymentRequest


class Store:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with getattr(self, "lock", threading.RLock()):
            self.mandates: dict[str, Mandate] = {}
            self.decisions: dict[str, DecisionOut] = {}
            self.requests: dict[str, PaymentRequest] = {}
            self.order: list[str] = []  # decision ids, oldest first
            # per-mandate history used by L1 rules: (timestamp, payee, amount, decision, status)
            self.history: dict[str, list[dict]] = {}

    def add_mandate(self, m: Mandate) -> None:
        with self.lock:
            self.mandates[m.mandate_id] = m
            self.history.setdefault(m.mandate_id, [])

    def add_decision(self, d: DecisionOut, req: PaymentRequest, at: datetime) -> None:
        with self.lock:
            self.decisions[d.decision_id] = d
            self.requests[d.decision_id] = req
            self.order.append(d.decision_id)
            self.history.setdefault(d.mandate_id, []).append(
                {"decision_id": d.decision_id, "at": at, "payee": d.payee_vpa, "amount": d.amount,
                 "decision": d.decision, "status": d.status}
            )

    def update_status(self, decision_id: str, status: str) -> None:
        with self.lock:
            for h in self.history.get(self.decisions[decision_id].mandate_id, []):
                if h["decision_id"] == decision_id:
                    h["status"] = status

    def mandate_history(self, mandate_id: str) -> list[dict]:
        with self.lock:
            return list(self.history.get(mandate_id, []))

    def recent(self, limit: int = 50) -> list[DecisionOut]:
        with self.lock:
            return [self.decisions[i] for i in reversed(self.order[-limit:])]
