"""Managed orders and their state machine (T17)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import Field

from app.domain import AutonomyLevel, OrderIntent, Timeframe
from app.domain.base import MutableDomainModel


class OrderState(StrEnum):
    CREATED = "created"
    RISK_APPROVED = "risk_approved"
    SUGGESTED = "suggested"  # Suggest mode: shown to the user, never sent
    AWAITING_APPROVAL = "awaiting_approval"
    SENDING = "sending"
    ACKED = "acked"  # pending order accepted by the platform
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CLOSED = "closed"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"  # no answer: reconcile before doing anything else


TERMINAL = {
    OrderState.CLOSED,
    OrderState.REJECTED,
    OrderState.EXPIRED,
    OrderState.CANCELLED,
    OrderState.SUGGESTED,
}

_ALLOWED: dict[OrderState, set[OrderState]] = {
    OrderState.CREATED: {OrderState.RISK_APPROVED, OrderState.REJECTED},
    OrderState.RISK_APPROVED: {
        OrderState.SUGGESTED,
        OrderState.AWAITING_APPROVAL,
        OrderState.SENDING,
        OrderState.REJECTED,
    },
    OrderState.AWAITING_APPROVAL: {
        OrderState.SENDING,
        OrderState.EXPIRED,
        OrderState.CANCELLED,
        OrderState.REJECTED,
    },
    OrderState.SENDING: {
        OrderState.ACKED,
        OrderState.FILLED,
        OrderState.PARTIALLY_FILLED,
        OrderState.REJECTED,
        OrderState.UNKNOWN,
    },
    OrderState.UNKNOWN: {OrderState.SENDING, OrderState.ACKED, OrderState.FILLED, OrderState.REJECTED},
    OrderState.ACKED: {
        OrderState.FILLED,
        OrderState.PARTIALLY_FILLED,
        OrderState.CANCELLED,
        OrderState.EXPIRED,
    },
    OrderState.PARTIALLY_FILLED: {OrderState.FILLED, OrderState.CANCELLED, OrderState.CLOSED},
    OrderState.FILLED: {OrderState.CLOSED},
}


class IllegalTransition(Exception):
    pass


class Transition(MutableDomainModel):
    state: OrderState
    at: datetime
    note: str = ""


class ManagedOrder(MutableDomainModel):
    intent: OrderIntent
    mode: AutonomyLevel
    paper: bool = False  # sent to the paper broker
    state: OrderState = OrderState.CREATED
    created_at: datetime
    strategy_id: str | None = None
    planned_entry: Decimal | None = None  # price when the idea was made
    demo_only: bool = False  # not approved: may be sent to a demo account, never to real money
    wide_stop_ok: bool = False  # the strategy declares stops wider than 5 x ATR
    p_win: float | None = None  # T27: what the probability model said when the order was made
    p_win_by: str | None = None
    p_target: float | None = None  # T28 planner odds of reaching the target first (shown in the T30 debrief)
    atr: Decimal | None = None
    signal_bar_close: datetime | None = None
    tradable_from: datetime | None = (
        None  # first price after that candle, when the market was shut at its close
    )
    timeframe: Timeframe | None = None
    approval_expires_at: datetime | None = None
    approved_lots: Decimal | None = None
    position_id: str | None = None
    order_id: str | None = None
    fill_price: Decimal | None = None
    reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    history: list[Transition] = Field(default_factory=list)
    attempts: int = 0

    @property
    def client_order_id(self) -> str:
        return self.intent.client_order_id

    def move(self, to: OrderState, at: datetime, note: str = "") -> None:
        if to not in _ALLOWED.get(self.state, set()):
            raise IllegalTransition(f"{self.state.value} → {to.value}")
        self.state = to
        self.history.append(Transition(state=to, at=at, note=note))
