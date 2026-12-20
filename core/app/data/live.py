"""Live side of market data: an in-process event bus, a tick → M1 bar builder, tick throttling for the UI
(max 4 updates per second per symbol) and spread tracking (rolling median / percentiles)."""

from __future__ import annotations

import asyncio
import bisect
import contextlib
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from app.domain import Bar, Quote, Timeframe

Handler = Callable[[Any], Awaitable[None] | None]


@dataclass(frozen=True)
class BarClosed:
    source: str
    symbol: str
    timeframe: Timeframe
    bar: Bar


@dataclass(frozen=True)
class Tick:
    source: str
    quote: Quote


class EventBus:
    """Tiny async pub/sub. Handlers run in order; one failing handler never stops the others."""

    def __init__(self) -> None:
        self._subs: dict[type, list[Handler]] = defaultdict(list)
        self.errors: list[tuple[str, BaseException]] = []

    def subscribe(self, event_type: type, handler: Handler) -> Callable[[], None]:
        self._subs[event_type].append(handler)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._subs[event_type].remove(handler)

        return unsubscribe

    async def publish(self, event: object) -> None:
        for handler in list(self._subs.get(type(event), ())):
            try:
                result = handler(event)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:  # keep the bus alive; surface the problem in the health panel
                self.errors.append((getattr(handler, "__name__", repr(handler)), e))


class TickThrottle:
    """Lets at most ``hz`` ticks per second per symbol through; the newest tick always wins."""

    def __init__(self, hz: float = 4.0) -> None:
        self.interval = timedelta(seconds=1 / hz)
        self._last: dict[str, datetime] = {}

    def allow(self, q: Quote, now: datetime) -> bool:
        last = self._last.get(q.symbol)
        if last is not None and now - last < self.interval:
            return False
        self._last[q.symbol] = now
        return True


class BarBuilder:
    """Builds BID M1 bars from ticks. A bar is published when the first tick of a later minute arrives
    (or ``flush`` is called at the minute boundary), so consumers only ever see CLOSED bars."""

    def __init__(self, source: str, bus: EventBus, timeframe: Timeframe = Timeframe.M1) -> None:
        self.source = source
        self.bus = bus
        self.timeframe = timeframe
        self._open: dict[str, dict[str, Any]] = {}

    def _start(self, ts: datetime) -> datetime:
        step = self.timeframe.seconds
        return datetime.fromtimestamp(int(ts.timestamp()) // step * step, ts.tzinfo)

    async def on_quote(self, q: Quote) -> None:
        start = self._start(q.ts)
        cur = self._open.get(q.symbol)
        if cur is not None and cur["start"] != start:
            await self._emit(q.symbol)
            cur = None
        if cur is None:
            self._open[q.symbol] = {
                "start": start,
                "o": q.bid,
                "h": q.bid,
                "l": q.bid,
                "c": q.bid,
                "n": 1,
                "spreads": [q.spread],
            }
            return
        cur["h"] = max(cur["h"], q.bid)
        cur["l"] = min(cur["l"], q.bid)
        cur["c"] = q.bid
        cur["n"] += 1
        cur["spreads"].append(q.spread)

    async def flush(self, now: datetime) -> None:
        """Close every bar whose minute has ended (call on a timer: quiet markets send no next tick)."""
        for symbol, cur in list(self._open.items()):
            if cur["start"] + self.timeframe.delta <= now:
                await self._emit(symbol)

    async def _emit(self, symbol: str) -> None:
        cur = self._open.pop(symbol)
        spreads = sorted(cur["spreads"])
        bar = Bar(
            ts_open=cur["start"],
            ts_close=cur["start"] + self.timeframe.delta,
            open=cur["o"],
            high=cur["h"],
            low=cur["l"],
            close=cur["c"],
            tick_volume=cur["n"],
            spread=spreads[len(spreads) // 2],
        )
        await self.bus.publish(BarClosed(self.source, symbol, self.timeframe, bar))


class SpreadTracker:
    """Rolling spread statistics per symbol (last ``window`` samples). Used by the risk manager's spread
    filter and the backtester's cost model."""

    def __init__(self, window: int = 2000) -> None:
        self.window = window
        self._samples: dict[str, deque[Decimal]] = defaultdict(lambda: deque(maxlen=window))
        self._sorted: dict[str, list[Decimal]] = defaultdict(list)

    def add(self, symbol: str, spread: Decimal) -> None:
        samples, ordered = self._samples[symbol], self._sorted[symbol]
        if len(samples) == self.window:
            old = samples[0]
            del ordered[bisect.bisect_left(ordered, old)]
        samples.append(spread)
        bisect.insort(ordered, spread)

    def add_quote(self, q: Quote) -> None:
        self.add(q.symbol, q.spread)

    def count(self, symbol: str) -> int:
        return len(self._samples.get(symbol, ()))

    def percentile(self, symbol: str, p: float) -> Decimal | None:
        ordered = self._sorted.get(symbol)
        if not ordered:
            return None
        idx = min(len(ordered) - 1, max(0, round(p / 100 * (len(ordered) - 1))))
        return ordered[idx]

    def median(self, symbol: str) -> Decimal | None:
        return self.percentile(symbol, 50)

    def is_wide(
        self, symbol: str, spread: Decimal, multiple: Decimal = Decimal(2), min_samples: int = 50
    ) -> bool:
        """True when ``spread`` exceeds ``multiple`` x the usual (median) spread. Too few samples → False."""
        med = self.median(symbol)
        if med is None or self.count(symbol) < min_samples:
            return False
        return spread > med * multiple
