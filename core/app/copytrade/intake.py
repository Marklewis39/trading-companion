"""Where a copied trader's open positions come from (T19).

``ConnectorSource`` polls an account through a connector. For another trader's MetaTrader account the user logs
MetaTrader in with the investor (read-only) password; nothing here can send an order.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from app.connectors.base import Connector
from app.connectors.errors import ConnectorError
from app.copytrade.models import TraderHistory
from app.domain import AccountState, Position, SymbolSpec


class SourceChanged(Exception):
    """The account was switched while it was being read."""


@dataclass(frozen=True)
class Snapshot:
    account: AccountState
    positions: list[Position]

    @property
    def ref(self) -> str:
        return account_ref(self.account.account_id)


def account_ref(account_id: str) -> str:
    """A stable label for an account that does not show its number."""
    return hashlib.sha256(account_id.encode()).hexdigest()[:12]


class Source(Protocol):
    @property
    def confirms_closes(self) -> bool: ...

    async def read(self) -> Snapshot: ...

    async def spec(self, symbol: str) -> SymbolSpec | None: ...

    async def closed_at(self, position_id: str) -> Decimal | None:
        """The closing price once the platform's history confirms the position is closed, else None."""
        ...

    async def record(self) -> TraderHistory | None:
        """The whole history, for the danger checks; None when the source has none."""
        ...


class ConnectorSource:
    def __init__(self, conn: Connector) -> None:
        self.conn = conn
        self._specs: dict[str, SymbolSpec] = {}

    @property
    def confirms_closes(self) -> bool:
        return hasattr(self.conn, "position_outcome")

    async def read(self) -> Snapshot:
        before = await self.conn.account()
        positions = await self.conn.positions()
        after = await self.conn.account()
        if before.account_id != after.account_id:
            raise SourceChanged("the account was switched while it was being read")
        return Snapshot(after, positions)

    async def spec(self, symbol: str) -> SymbolSpec | None:
        if symbol not in self._specs:
            self._specs = {s.symbol: s for s in await self.conn.list_symbols()}
        return self._specs.get(symbol)

    async def closed_at(self, position_id: str) -> Decimal | None:
        outcome = getattr(self.conn, "position_outcome", None)
        if outcome is None:
            return None
        try:
            done = await outcome(position_id)
        except ConnectorError:
            return None
        return None if done is None else done.close_price

    async def record(self) -> TraderHistory | None:
        read = getattr(self.conn, "track_record", None)
        return None if read is None else await read()
