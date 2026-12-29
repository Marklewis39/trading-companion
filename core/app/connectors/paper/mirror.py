"""Paper account priced by a live connector (T23).

When MT5 (or another live connector) is connected, practice trades must use the broker's real symbols, prices and
history, not made-up ones. ``LivePaperBroker`` is the normal paper broker with three changes:

- symbol specs come from the live account (``XAUUSD.m`` with the broker's own contract size and tick value);
- price history (``get_bars``) is read from the live account;
- ``refresh()`` pulls every live tick since the last call for the symbols in use and feeds them in as 1-bar steps, so stops and targets of
  paper positions trigger on real prices. Currency conversion rates come from the same quotes.

It never sends anything to the live account: the live connector is used for reading only.

With ``stream=True`` (exchanges and brokers over the internet) the connector's price stream is listened to instead: one stream for all symbols in use, restarted when that list changes or the line drops.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal

from app.connectors.base import Capability, Connector
from app.connectors.errors import ConnectorError
from app.domain import Bar, Quote, StaticFxConverter, SymbolSpec, Timeframe

from .broker import PaperBroker, PaperConfig, SqliteStateStore

# A quote is moved to "now" only if it is at most this old; older quotes keep their own time, so a closed market
# shows as stale (and paper orders are refused) instead of looking fresh.
FRESH = timedelta(seconds=5)
STREAM_RETRY = 3.0  # seconds before a dropped price stream is started again


class LivePaperBroker(PaperBroker):
    def __init__(
        self,
        live: Connector,
        specs: Iterable[SymbolSpec],
        config: PaperConfig | None = None,
        *,
        store: SqliteStateStore | None = None,
        stream: bool = False,
    ) -> None:
        self.live = live
        self._use_stream = stream
        self.rates = StaticFxConverter()
        super().__init__(specs, config, fx=self.rates, store=store)
        self.tracked: set[str] = set()
        self._last: dict[str, Quote] = {}
        self._batch = False  # inside refresh(): many ticks, one save
        self._saved_at = 0.0
        self._saved_book: object = None
        self._heard: list[Quote] = []  # from the price stream, since the last refresh
        self._stream: asyncio.Task[None] | None = None
        self._streamed: frozenset[str] = frozenset()
        self._stream_at = 0.0

    async def disconnect(self) -> None:
        if self._stream is not None:
            self._stream.cancel()
            self._stream = None
        await super().disconnect()

    async def get_bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        return await self.live.get_bars(symbol, timeframe, start, end)

    @property
    def bar_grace(self) -> timedelta:
        """The candles are the platform's own, so its waiting time counts."""
        own: timedelta = getattr(self.live, "bar_grace", timedelta(seconds=3))
        return own

    async def forming_bar(self, symbol: str, timeframe: Timeframe) -> Bar | None:
        get = getattr(self.live, "forming_bar", None)
        return await get(symbol, timeframe) if get is not None else None

    def track(self, *symbols: str) -> None:
        """Keep these symbols priced (watchlist, a symbol being planned), plus the FX pairs their money needs."""
        for s in symbols:
            if s not in self._specs:
                continue
            self.tracked.add(s)

    def _needs(self, symbol: str) -> set[str]:
        """The symbol plus the FX pairs that turn its money (tick value, quote currency) into the account's."""
        spec = self._specs.get(symbol)
        if spec is None:
            return set()
        pairs = {self._fx_symbol(ccy) for ccy in {spec.tick_value_ccy, spec.quote}}
        return {symbol} | {p for p in pairs if p}

    def _fx_symbol(self, ccy: str) -> str | None:
        """The broker's symbol for ccy against the account currency (``GBPUSD.m`` for GBP in a USD account)."""
        acct = self.config.currency
        if ccy == acct:
            return None
        for name, spec in self._specs.items():
            if {spec.base, spec.quote} == {ccy, acct} and spec.asset_class.value == "fx":
                return name
        return None

    def in_use(self) -> set[str]:
        """Symbols to keep priced: tracked ones, open positions and orders (also after a restart), and their FX."""
        symbols = (
            self.tracked
            | {p.symbol for p in self.state.positions.values()}
            | {o.symbol for o in self.state.orders.values()}
        )
        return set().union(*(self._needs(s) for s in symbols))

    async def refresh(self) -> list[Quote]:
        """Every live price change since the last call, for every symbol in use, applied in time order. Connectors
        without a tick history (``ticks_since``) give their latest quote."""
        since = getattr(self.live, "ticks_since", None)
        ticks: list[Quote] = []
        used = self.in_use()
        streaming = self._use_stream and Capability.STREAMING in self.live.capabilities
        if streaming:
            self._listen(frozenset(used))
            ticks, self._heard = self._heard, []
        for symbol in sorted(used):
            last = self._last.get(symbol)
            if streaming and last is not None:
                continue
            try:
                if since is not None and last is not None:
                    ticks += await since(symbol, last)
                else:
                    ticks.append(await self.live.quote(symbol))
            except ConnectorError:
                continue  # market closed or symbol hidden: keep the last price
        ticks.sort(key=lambda q: q.ts)
        self._batch = True
        try:
            changed = [q for q in ticks if self._apply(q)]
        finally:
            self._batch = False
        if changed:
            self._save_batch()
        return changed

    def _listen(self, symbols: frozenset[str]) -> None:
        """Keep one price stream running for ``symbols``."""
        alive = self._stream is not None and not self._stream.done()
        if (alive and symbols == self._streamed) or not symbols:
            return
        if not alive and symbols == self._streamed and time.monotonic() - self._stream_at < STREAM_RETRY:
            return
        if self._stream is not None:
            self._stream.cancel()
        self._streamed, self._stream_at = symbols, time.monotonic()

        async def run() -> None:
            with contextlib.suppress(ConnectorError):
                async for q in self.live.stream_quotes(sorted(symbols)):
                    self._heard.append(q)

        self._stream = asyncio.create_task(run())

    def _save(self) -> None:
        if not self._batch:
            super()._save()

    def _save_batch(self) -> None:
        """Save at once when a trade, an order or the balance changed; plain price moves at most once a second."""
        s = self.state
        book = (tuple(s.positions), tuple(s.orders), s.balance)
        if book != self._saved_book or time.monotonic() - self._saved_at >= 1:
            super()._save()
            self._saved_book, self._saved_at = book, time.monotonic()

    def _apply(self, q: Quote) -> bool:
        last = self._last.get(q.symbol)
        if last is not None and q.ts <= last.ts:
            return False
        self._last[q.symbol] = q
        spec = self._specs[q.symbol]
        if spec.asset_class.value == "fx":
            with contextlib.suppress(ValueError):
                self.rates.set_rate(spec.base, spec.quote, (q.bid + q.ask) / 2)
        now = self.state.now
        if now is None or q.ts >= now:
            at = q.ts
        elif now - q.ts <= FRESH:
            at = now  # another symbol's quote moved the clock a moment ahead: keep time monotonic
        else:
            self._set_price(q.symbol, q.bid, q.ask, q.ts)  # an old price (quiet or closed market): no bar
            return True
        prev = self.state.prices.get(q.symbol)
        start = prev.bid if prev is not None else q.bid
        self.feed_bar(
            q.symbol,
            Bar(
                ts_open=at - timedelta(milliseconds=1),
                ts_close=at,
                open=start,
                high=max(start, q.bid),
                low=min(start, q.bid),
                close=q.bid,
                spread=max(q.ask - q.bid, Decimal(0)),
            ),
        )  # ends with the price at the bar's close (the quote's bid, ask = bid + spread)
        return True
