"""Orders, positions, deals and account state, as seen by every connector."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import AwareDatetime, Field, model_validator

from .base import DomainModel, MutableDomainModel
from .money import ZERO, uuid7


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"

    @property
    def sign(self) -> int:
        return 1 if self is Side.BUY else -1

    @property
    def opposite(self) -> Side:
        return Side.SELL if self is Side.BUY else Side.BUY


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"


class OrderStatus(StrEnum):
    NEW = "new"
    WORKING = "working"  # pending limit/stop resting at the broker
    FILLED = "filled"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"  # timeout: must be reconciled with the broker


class PositionMode(StrEnum):
    NETTING = "netting"  # one position per symbol (exchanges, MT5 netting accounts)
    HEDGING = "hedging"  # several positions per symbol allowed (typical MT5 retail)


class DealKind(StrEnum):
    ENTRY = "entry"
    EXIT = "exit"
    SWAP = "swap"
    FUNDING = "funding"
    COMMISSION = "commission"


class CloseReason(StrEnum):
    MANUAL = "manual"
    STOP_LOSS = "stop_loss"
    TAKE_PROFIT = "take_profit"
    STOP_OUT = "stop_out"
    TIME_STOP = "time_stop"
    REDUCED = "reduced"  # netting: opposite order reduced the position


class OrderIntent(DomainModel):
    """What the risk manager allows to be sent. ``client_order_id`` makes sending idempotent."""

    client_order_id: str = Field(default_factory=lambda: str(uuid7()))
    symbol: str
    side: Side
    type: OrderType = OrderType.MARKET
    lots: Decimal = Field(gt=0)
    price: Decimal | None = Field(default=None, gt=0, description="Required for limit/stop orders")
    stop_loss: Decimal | None = Field(default=None, gt=0)
    take_profit: Decimal | None = Field(default=None, gt=0)
    expires_at: AwareDatetime | None = None
    max_slippage: Decimal | None = Field(default=None, ge=0, description="Price units")
    comment: str = ""
    origin: str = Field(default="manual", description="plan id / strategy id / 'manual'")

    @model_validator(mode="after")
    def _check(self) -> OrderIntent:
        if self.type is not OrderType.MARKET and self.price is None:
            raise ValueError("limit and stop orders need a price")
        if self.type is OrderType.MARKET and self.price is not None:
            raise ValueError("market orders must not carry a price")
        return self


class Order(MutableDomainModel):
    id: str
    client_order_id: str
    symbol: str
    side: Side
    type: OrderType
    lots: Decimal
    price: Decimal | None = None
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    status: OrderStatus = OrderStatus.NEW
    created_at: AwareDatetime
    expires_at: AwareDatetime | None = None
    filled_at: AwareDatetime | None = None
    fill_price: Decimal | None = None
    message: str = ""
    origin: str = "manual"


class Position(MutableDomainModel):
    id: str
    symbol: str
    side: Side
    lots: Decimal
    open_price: Decimal
    open_time: AwareDatetime
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    swap: Decimal = ZERO  # accumulated, account currency (negative = paid)
    commission: Decimal = ZERO  # accumulated, account currency (negative = paid)
    client_order_id: str = ""
    origin: str = "manual"


class Deal(DomainModel):
    """An executed event that changed the balance or a position (broker 'deal' / exchange 'trade')."""

    id: str
    symbol: str
    kind: DealKind
    time: AwareDatetime
    position_id: str | None = None
    order_id: str | None = None
    side: Side | None = None
    lots: Decimal = ZERO
    price: Decimal | None = None
    profit: Decimal = ZERO  # realised price P&L, account currency
    commission: Decimal = ZERO
    swap: Decimal = ZERO
    reason: CloseReason | None = None

    @property
    def net(self) -> Decimal:
        return self.profit + self.commission + self.swap


class AccountState(DomainModel):
    account_id: str
    currency: str
    balance: Decimal
    equity: Decimal
    margin_used: Decimal = ZERO
    leverage: Decimal | None = None
    is_cent: bool = False
    trade_allowed: bool = True
    as_of: datetime

    @property
    def free_margin(self) -> Decimal:
        return self.equity - self.margin_used

    @property
    def margin_level(self) -> Decimal | None:
        """Equity / margin x 100 (percent); None when no margin is used."""
        return None if self.margin_used == 0 else self.equity / self.margin_used * 100


class ErrorCode(StrEnum):
    """Common rejection/failure reasons; every connector maps its native codes to these."""

    CONNECTION_LOST = "connection_lost"
    AUTH_FAILED = "auth_failed"
    MARKET_CLOSED = "market_closed"
    INSUFFICIENT_MARGIN = "insufficient_margin"
    INVALID_VOLUME = "invalid_volume"
    INVALID_STOPS = "invalid_stops"
    INVALID_ORDER = "invalid_order"
    PRICE_CHANGED = "price_changed"
    RATE_LIMITED = "rate_limited"
    PERMISSION_DENIED = "permission_denied"
    NOT_FOUND = "not_found"
    UNKNOWN = "unknown"


class OrderAck(DomainModel):
    """Result of place/modify/cancel/close. Business rejections are acks with ``error`` set;
    connectivity problems raise ``ConnectorError`` instead."""

    client_order_id: str
    status: OrderStatus
    order_id: str | None = None
    position_id: str | None = None
    fill_price: Decimal | None = None
    duplicate: bool = False
    error: ErrorCode | None = None
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.error is None
