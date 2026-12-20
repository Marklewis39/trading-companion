"""Symbol registry: one list of every tradable symbol across all connected accounts.

Maps the canonical name (XAUUSD, US30, BTC/USDT) to each account's own name (XAUUSD.m, DJ30, BTCUSDT…)
and keeps each account's spec. Specs change (spreads, swaps, margin), so they are refreshed at startup and
once a day.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.connectors.base import Connector
from app.domain import AssetClass, SymbolSpec


@dataclass(frozen=True)
class Listing:
    account: str
    spec: SymbolSpec

    @property
    def broker_symbol(self) -> str:
        return self.spec.symbol


class SymbolRegistry:
    def __init__(
        self, *, refresh_every: timedelta = timedelta(days=1), now: Callable[[], datetime] | None = None
    ) -> None:
        self.refresh_every = refresh_every
        self._now = now or (lambda: datetime.now(UTC))
        self._by_account: dict[str, dict[str, SymbolSpec]] = {}
        self._refreshed: dict[str, datetime] = {}

    def add(self, account: str, specs: list[SymbolSpec]) -> None:
        """Replace an account's symbol list."""
        self._by_account[account] = {s.symbol: s for s in specs}
        self._refreshed[account] = self._now()

    async def refresh(self, account: str, connector: Connector) -> int:
        specs = await connector.list_symbols()
        self.add(account, specs)
        return len(specs)

    def needs_refresh(self, account: str) -> bool:
        last = self._refreshed.get(account)
        return last is None or self._now() - last >= self.refresh_every

    def accounts(self) -> list[str]:
        return sorted(self._by_account)

    def listings(self, canonical: str) -> list[Listing]:
        """Every account that offers this instrument, with its own symbol name and spec."""
        return [
            Listing(account, spec)
            for account, specs in sorted(self._by_account.items())
            for spec in specs.values()
            if spec.canonical == canonical
        ]

    def spec(self, account: str, symbol: str) -> SymbolSpec | None:
        """Look up by the account's own symbol name OR by the canonical name."""
        specs = self._by_account.get(account, {})
        if symbol in specs:
            return specs[symbol]
        return next((s for s in specs.values() if s.canonical == symbol), None)

    def canonical_names(self, asset_class: AssetClass | None = None) -> list[str]:
        names = {
            s.canonical
            for specs in self._by_account.values()
            for s in specs.values()
            if asset_class is None or s.asset_class is asset_class
        }
        return sorted(names)

    def search(self, text: str, limit: int = 20) -> list[Listing]:
        t = text.strip().upper()
        hits = [
            Listing(a, s)
            for a, specs in sorted(self._by_account.items())
            for s in specs.values()
            if t in s.canonical.upper() or t in s.symbol.upper()
        ]
        hits.sort(key=lambda listing: (listing.spec.canonical.upper() != t, len(listing.spec.canonical)))
        return hits[:limit]
