"""Made-up traders on a made-up market, with the same hourly prices available as candles."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd

from app.copytrade.models import CashFlow, TraderHistory, TraderTrade

T0 = datetime(2023, 1, 2, tzinfo=UTC)
HOUR = 3600
UNIT = 100_000.0  # EURUSD: $100,000 per 1.0 per lot


class Market:
    def __init__(self, months: int = 24, seed: int = 1, vol: float = 0.0009, revert: float = 0.0) -> None:
        n = months * 21 * 24
        days = pd.bdate_range(T0, periods=months * 21, tz="UTC")
        self.t = [d.to_pydatetime() + timedelta(hours=h) for d in days for h in range(24)]
        rng = np.random.default_rng(seed)
        x = np.zeros(n + 1)
        for i, e in enumerate(rng.normal(0, vol, n)):
            x[i + 1] = x[i] * (1 - revert) + e
        p = 1.1 * np.exp(x)
        self.o, self.c = p[:-1], p[1:]
        wick = np.abs(rng.normal(0, vol / 3, n))
        self.h, self.lo = np.maximum(self.o, self.c) + wick, np.minimum(self.o, self.c) - wick
        self.n = n

    def bars(self) -> dict[str, tuple[pd.DataFrame, int]]:
        df = pd.DataFrame(
            {"ts_open": self.t, "open": self.o, "high": self.h, "low": self.lo, "close": self.c}
        )
        return {"EURUSD": (df, HOUR)}


class Book:
    def __init__(self, market: Market, deposit: float = 10_000) -> None:
        self.m, self.trades = market, list[TraderTrade]()
        self.flows = [CashFlow(time=T0 - timedelta(days=1), amount=deposit)]

    def add(self, i: int, j: int | None, side: int, lots: float, *, stop: float | None = None,
            exit_price: float | None = None) -> TraderTrade:  # fmt: skip
        """Open at the open of hour ``i``, close at the open of hour ``j`` (None: still open at the end)."""
        o = float(self.m.o[i])
        c = exit_price if exit_price is not None else float(self.m.o[j] if j is not None else self.m.c[-1])
        t = TraderTrade(id=str(len(self.trades) + 1), symbol="EURUSD", side=side, lots=lots, opened=self.m.t[i],
                        closed=None if j is None else self.m.t[j], open_price=o, close_price=c,
                        profit=round((c - o) * side * lots * UNIT, 2), stop=stop)  # fmt: skip
        self.trades.append(t)
        return t

    def history(self) -> TraderHistory:
        return TraderHistory(source="csv", currency="USD", trades=self.trades, flows=self.flows)


def steady(market: Market, edge: float = 0.62, seed: int = 3) -> TraderHistory:
    """Right a bit more often than wrong, always with a stop, one small trade at a time."""
    b, rng, i = Book(market), np.random.default_rng(seed), 24
    while i + 30 < market.n:
        j = i + int(rng.integers(8, 24))
        good = 1 if market.o[j] > market.o[i] else -1
        side = good if rng.random() < edge else -good
        stop = market.o[i] * (1 - side * 0.006)
        path = market.lo[i:j] if side > 0 else market.h[i:j]
        hit = np.nonzero((path - stop) * side <= 0)[0]
        if hit.size:
            b.add(i, i + int(hit[0]) + 1, side, 0.1, stop=stop, exit_price=float(stop))
            j = i + int(hit[0]) + 1
        else:
            b.add(i, j, side, 0.1, stop=stop)
        i = j + int(rng.integers(2, 12))
    return b.history()


def martingale(market: Market, seed: int = 4) -> TraderHistory:
    """Doubles the size after every loss, back to the start after a win."""
    b, rng, i, lots = Book(market, 50_000), np.random.default_rng(seed), 24, 0.05
    while i + 20 < market.n:
        j = i + int(rng.integers(4, 12))
        t = b.add(i, j, 1 if rng.random() < 0.5 else -1, lots, stop=float(market.o[i] * 0.97))
        lots = 0.05 if t.net > 0 else min(lots * 2, 3.2)
        i = j + 3
    return b.history()


def grid(market: Market, step: float = 0.002) -> TraderHistory:
    """Buys every fixed step down, sells each one a step higher, no stop-loss."""
    b, held, floor = Book(market, 20_000), dict[int, int](), market.lo.min()
    for i in range(1, market.n):
        level = int(np.floor((market.o[i] - floor) / step))
        for k in [k for k in held if market.o[i] >= floor + (k + 1) * step]:
            _grid_close(b, held.pop(k), i, floor + (k + 1) * step)
        if level not in held and len(held) < 12 and market.o[i] <= market.o[i - 1]:
            held[level] = len(b.trades)
            o = floor + level * step
            b.trades.append(TraderTrade(id=f"g{len(b.trades)}", symbol="EURUSD", side=1, lots=0.1, opened=market.t[i], closed=None,
                                        open_price=o, close_price=o, profit=0))  # fmt: skip
    for at in held.values():
        _grid_close(b, at, None, float(market.c[-1]))
    return b.history()


def _grid_close(b: Book, at: int, i: int | None, price: float) -> None:
    t = b.trades[at]
    b.trades[at] = t.model_copy(update={"closed": None if i is None else b.m.t[i], "close_price": price,
                                        "profit": round((price - t.open_price) * t.lots * UNIT, 2)})  # fmt: skip


def never_takes_a_loss(market: Market, seed: int = 5) -> TraderHistory:
    """No stop-loss: winners are closed quickly, losers are held until they come back or the history ends."""
    b, rng, i = Book(market), np.random.default_rng(seed), 24
    while i + 10 < market.n:
        side = 1 if rng.random() < 0.5 else -1
        target = market.o[i] * (1 + side * 0.0015)
        later = market.o[i + 1 :]
        hit = np.nonzero((later - target) * side >= 0)[0]
        b.add(i, i + 1 + int(hit[0]) if hit.size else None, side, 0.1)
        i += int(rng.integers(30, 60))
    return b.history()
