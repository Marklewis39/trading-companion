"""Rebuild a trader's equity curve from their trades, and measure it without counting deposits as profit (T18).

Open trades are priced with the market's own candles when they are available, otherwise with the prices the trader's
own trades show (every open and close is a known price). The second way misses moves between those moments, so it
can only understate a hidden loss; ``Curve.priced`` says which was used.

Returns are time-weighted: each step's profit over the equity just before it; deposits and withdrawals change the
equity, never the return.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from app.copytrade.models import TraderHistory, TraderTrade

Arr = np.ndarray[Any, np.dtype[np.float64]]
IArr = np.ndarray[Any, np.dtype[np.int64]]
MIN_INSIDE = 0.8  # candles are trusted when this share of the trades' prices lies inside them
TOLERANCE = 0.0015


def sec(t: Any) -> int:
    return int(t.timestamp())


@dataclass
class Prices:
    """Known prices of one symbol: ``times`` (seconds) ascending."""

    times: IArr
    prices: Arr

    def at(self, t: IArr | int) -> Arr:
        i = np.searchsorted(self.times, t, side="right") - 1
        return np.asarray(self.prices[np.maximum(i, 0)])


@dataclass
class Curve:
    times: IArr
    equity: Arr  # after the flows at that moment
    balance: Arr
    index: Arr  # time-weighted growth of 1.0, open trades included
    index_balance: Arr  # the same from closed trades only
    leverage: Arr  # total position value / equity
    floating: Arr
    vpu: dict[str, float]  # account money per 1.0 price move, per trade id
    priced: list[str] = field(default_factory=list)  # symbols priced with real candles
    mae: dict[str, float] = field(default_factory=dict)  # worst floating result per trade id (money, <= 0)
    book: dict[str, Prices] = field(default_factory=dict)

    def equity_at(self, t: int) -> float:
        i = int(np.searchsorted(self.times, t, side="right")) - 1
        return float(self.equity[max(i, 0)])


def values_per_unit(trades: list[TraderTrade]) -> dict[str, float]:
    """Money per 1.0 of price, from each trade's own profit. Trades that barely moved use their symbol's median."""
    per_lot: dict[str, list[float]] = defaultdict(list)
    own: dict[str, float] = {}
    for t in trades:
        move = (t.close_price - t.open_price) * t.side
        if abs(move) / t.open_price > 2e-4 and move * t.profit > 0:
            own[t.id] = t.profit / move
            per_lot[t.symbol].append(own[t.id] / t.lots)
    med = {s: float(np.median(v)) for s, v in per_lot.items()}
    return {t.id: own.get(t.id, med.get(t.symbol, 0.0) * t.lots) for t in trades}


def usable(bars: pd.DataFrame, trades: list[TraderTrade], step: int) -> Prices | None:
    """The candles as prices on the trades' own clock, or None when the trades do not fit them (another broker's
    market, made-up prices). Statements use server time: shifts of 0 to 3 hours are tried."""
    if bars.empty:
        return None
    start = (
        pd.to_datetime(bars["ts_open"], utc=True).astype("datetime64[ns, UTC]").astype("int64") // 10**9
    ).to_numpy()
    hi, lo, c = (bars[k].to_numpy(float) for k in ("high", "low", "close"))
    points = [(sec(t.opened), t.open_price) for t in trades]
    points += [(sec(t.closed), t.close_price) for t in trades if t.closed is not None]
    when, px = np.array([p[0] for p in points]), np.array([p[1] for p in points])
    best, shift = 0.0, 0
    for h in (0, 1, 2, 3):
        i = np.searchsorted(start + h * 3600, when, side="right") - 1
        seen = i >= 0
        if seen.mean() < 0.2:  # candles cover too little of the history
            continue
        j = i[seen]
        inside = (px[seen] <= hi[j] * (1 + TOLERANCE)) & (px[seen] >= lo[j] * (1 - TOLERANCE))
        share = float(inside.mean())
        if share > best + 1e-9:
            best, shift = share, h * 3600
    return Prices(start + shift + step, c) if best >= MIN_INSIDE else None


def build(h: TraderHistory, bars: dict[str, tuple[pd.DataFrame, int]] | None = None) -> Curve:
    """``bars``: the trader's symbol → (candles with ts_open/high/low/close, candle length in seconds)."""
    trades = sorted(h.trades, key=lambda t: (t.opened, t.id))
    vpu = values_per_unit(trades)
    last = max([sec(t.closed) for t in trades if t.closed is not None] + [sec(t.opened) for t in trades])
    last += 1 if h.open else 0
    by_symbol: dict[str, list[TraderTrade]] = defaultdict(list)
    for t in trades:
        by_symbol[t.symbol].append(t)
    book: dict[str, Prices] = {}
    priced = []
    for s, ts in by_symbol.items():
        own: dict[int, float] = {}
        for t in ts:
            own[sec(t.opened)] = t.open_price
            own[sec(t.closed) if t.closed is not None else last] = t.close_price
        real = usable(bars[s][0], ts, bars[s][1]) if bars and s in bars else None
        if real is not None:
            priced.append(s)
            merged = dict(zip(real.times.tolist(), real.prices.tolist(), strict=True)) | own
        else:
            merged = own
        keys = sorted(merged)
        book[s] = Prices(np.array(keys, np.int64), np.array([merged[k] for k in keys], float))

    first = min(sec(trades[0].opened), min((sec(f.time) for f in h.flows), default=2**62))
    grid = {first - 1, last, *(sec(f.time) for f in h.flows)}
    for s, p in book.items():
        a, b = sec(by_symbol[s][0].opened), last
        grid.update(p.times[(p.times >= a) & (p.times <= b)].tolist())
    times = np.array(sorted(grid), np.int64)
    n = len(times)
    realised, floating, notional, flow = np.zeros(n), np.zeros(n), np.zeros(n), np.zeros(n)
    mae = {}
    for t in trades:
        i = int(np.searchsorted(times, sec(t.opened)))
        end = last if t.closed is None else sec(t.closed)
        j = int(np.searchsorted(times, end))
        seg = slice(i, j)
        px = book[t.symbol].at(times[seg])
        v = vpu[t.id]
        fl = (px - t.open_price) * t.side * v
        floating[seg] += fl
        notional[seg] += px * abs(v)
        if t.closed is None:
            floating[j:] += t.net
            notional[j:] += t.close_price * abs(v)
        else:
            realised[j:] += t.net
        if j > i:
            mae[t.id] = float(min(fl.min(), 0.0))
    for f in h.flows:
        flow[int(np.searchsorted(times, sec(f.time))) :] += f.amount
    balance = h.start_balance + flow + realised
    equity = balance + floating
    return Curve(times=times, equity=equity, balance=balance, floating=floating,
                 index=_growth(realised + floating, equity), index_balance=_growth(realised, balance),
                 leverage=np.where(equity > 0, notional / np.maximum(equity, 1e-9), 0.0), vpu=vpu, priced=priced, mae=mae,
                 book=book)  # fmt: skip


def _growth(pnl: Arr, money: Arr) -> Arr:
    """Chained growth: profit of each step over the money held before it (deposits are in ``money``, not ``pnl``).
    Losing everything (or more) is -100%; growth restarts from there when new money arrives."""
    step = np.diff(pnl)
    base = money[:-1]
    g = np.where(base > 0, 1 + step / np.where(base > 0, base, 1.0), 1.0)
    return np.concatenate([[1.0], np.cumprod(np.maximum(g, 1e-6))])


def daily(curve: Curve, values: Arr) -> pd.Series:
    """Last value per weekday (weekends join Friday's), forward-filled over quiet days."""
    s = pd.Series(values, index=pd.to_datetime(curve.times, unit="s", utc=True))
    d = s.groupby(s.index.normalize()).last()
    d = d.reindex(pd.date_range(d.index[0], d.index[-1], freq="D", tz="UTC")).ffill()
    keep = d.index.weekday < 5
    keep[-1] = True
    return d[keep]


def max_drawdown(values: Arr) -> float:
    peak = np.maximum.accumulate(values)
    return float((1 - values / peak).max()) if values.size else 0.0
