"""The interface every broker/exchange connector implements (T02).

Rules for implementers (see docs/connectors/HOWTO.md):
- All methods are async; prices/money are Decimal; times are UTC.
- ``place`` must be idempotent on ``client_order_id``: a repeated id returns the original ack with
  ``duplicate=True`` and never sends a second order.
- ``modify`` treats ``None`` as "leave unchanged". There is deliberately no way to remove a stop.
- No connector ever withdraws or transfers funds.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable, Sequence
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol, runtime_checkable

from app.domain import (
    AccountState,
    Bar,
    Deal,
    Order,
    OrderAck,
    OrderIntent,
    Position,
    Quote,
    SymbolSpec,
    Timeframe,
)


class Capability(StrEnum):
    MARKET_DATA = "market_data"
    HISTORY = "history"
    STREAMING = "streaming"
    TRADING = "trading"
    HEDGING = "hedging"
    NETTING = "netting"
    MODIFY_SLTP = "modify_sltp"
    PARTIAL_CLOSE = "partial_close"
    ACCOUNT_HISTORY = "account_history"


@runtime_checkable
class Connector(Protocol):
    name: str

    @property
    def capabilities(self) -> frozenset[Capability]: ...

    @property
    def connected(self) -> bool: ...

    async def connect(self) -> None: ...

    async def disconnect(self) -> None: ...

    async def list_symbols(self) -> list[SymbolSpec]: ...

    async def get_bars(
        self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[Bar]: ...

    async def quote(self, symbol: str) -> Quote: ...

    def stream_quotes(self, symbols: Sequence[str]) -> AsyncIterator[Quote]: ...

    async def account(self) -> AccountState: ...

    async def positions(self) -> list[Position]: ...

    async def orders(self) -> list[Order]: ...

    async def place(self, intent: OrderIntent) -> OrderAck: ...

    async def modify(
        self, target_id: str, *, stop_loss: Decimal | None = None, take_profit: Decimal | None = None
    ) -> OrderAck: ...

    async def cancel(self, order_id: str) -> OrderAck: ...

    async def close(
        self, position_id: str, lots: Decimal | None = None, *, client_order_id: str | None = None
    ) -> OrderAck: ...

    async def history(self, start: datetime, end: datetime) -> list[Deal]: ...


class InMemoryBarSource:
    """Bars held in memory, keyed by (symbol, timeframe). Used by the paper broker and tests."""

    def __init__(self) -> None:
        self._bars: dict[tuple[str, Timeframe], list[Bar]] = {}

    def add(self, symbol: str, timeframe: Timeframe, bars: Iterable[Bar]) -> None:
        lst = self._bars.setdefault((symbol, timeframe), [])
        lst.extend(bars)
        lst.sort(key=lambda b: b.ts_open)

    def get(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        return [b for b in self._bars.get((symbol, timeframe), []) if start <= b.ts_open < end]
