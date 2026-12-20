"""Triple-barrier labels (T27; López de Prado 2018, ch. 3): how each past trade idea of a strategy would have ended.

Barriers are the strategy's own: its stop, its first target, and its time limit (its own exit signal, else
``max_bars``). Market ideas fill at the next bar's open, like the backtester. A bar that opens beyond a barrier
fills at that open (gaps are not forgiven). A bar that touches both stop and target counts as a stop (the
cautious assumption). On the bar a pending order fills only the stop is checked.

``win`` means the trade made money after costs (spread and slippage in R), which is what the probability on an
idea card refers to.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import numpy as np

from app.domain import SymbolSpec, Timeframe
from app.lab.costs import CostSettings, Slippage, spread_series
from app.strategies import Signal, Strategy, run
from app.strategies.context import Features

Arr = np.ndarray[Any, np.dtype[np.float64]]
MAX_BARS = 100


@dataclass(frozen=True)
class Outcome:
    exit_bar: int
    exit_price: float
    reason: str  # target | stop | time
    r: float  # gross, in multiples of the initial risk


def triple_barrier(o: Arr, h: Arr, lo: Arr, c: Arr, *, fill_bar: int, entry: float, side: int, stop: float,
                   target: float | None, exit_open: int | None = None, max_bars: int = MAX_BARS,
                   pending: bool = False) -> Outcome:  # fmt: skip
    """``fill_bar``: the bar the trade is filled on (at ``entry``). ``exit_open``: the bar at whose open the
    strategy's own exit closes it."""
    risk = abs(entry - stop)
    if risk <= 0:
        raise ValueError("stop must differ from entry")
    n = len(c)

    def done(j: int, px: float, why: str) -> Outcome:
        return Outcome(j, px, why, (px - entry) * side / risk)

    for j in range(fill_bar, n):
        first = j == fill_bar
        if not first:
            if side > 0 and o[j] <= stop:
                return done(j, float(o[j]), "stop")
            if side < 0 and o[j] >= stop:
                return done(j, float(o[j]), "stop")
            if target is not None and (o[j] - target) * side >= 0:
                return done(j, float(o[j]), "target")
            if exit_open is not None and j >= exit_open:
                return done(j, float(o[j]), "time")
        if side > 0 and lo[j] <= stop:
            return done(j, stop, "stop")
        if side < 0 and h[j] >= stop:
            return done(j, stop, "stop")
        if target is not None and not (first and pending):
            if side > 0 and h[j] >= target:
                return done(j, target, "target")
            if side < 0 and lo[j] <= target:
                return done(j, target, "target")
        if j - fill_bar + 1 >= max_bars:
            return done(j, float(c[j]), "time")
    return done(n - 1, float(c[n - 1]), "time")


@dataclass
class Event:
    """One labelled trade idea."""

    strategy: str
    symbol: str
    timeframe: str
    at: int  # signal bar
    time: datetime  # close of the signal bar
    fill_bar: int
    exit_bar: int
    exit_time: datetime
    side: int
    entry: float
    stop: float
    target: float | None
    reason: str
    r: float
    cost_r: float
    regime: str
    signal: Signal

    @property
    def r_net(self) -> float:
        return self.r - self.cost_r

    @property
    def win(self) -> bool:
        return self.r_net > 0


def _fill(s: Signal, o: Arr, h: Arr, lo: Arr, t: int) -> tuple[int, float] | None:
    """Fill bar and price of the idea made at the close of bar t."""
    n = len(o)
    if t + 1 >= n:
        return None
    if s.order_type == "market":
        return t + 1, float(o[t + 1])
    last = min(n - 1, t + (s.expires_bars or MAX_BARS))
    for j in range(t + 1, last + 1):
        px = s.entry
        long = s.direction > 0
        if s.order_type == "limit":
            if long and lo[j] <= px:
                return j, min(px, float(o[j]))
            if not long and h[j] >= px:
                return j, max(px, float(o[j]))
        else:
            if long and h[j] >= px:
                return j, max(px, float(o[j]))
            if not long and lo[j] <= px:
                return j, min(px, float(o[j]))
    return None


def label(strategy: Strategy, f: Features, *, spec: SymbolSpec | None = None, costs: CostSettings | None = None,
          start: int = 0, gate_regime: bool = True, max_bars: int = MAX_BARS) -> list[Event]:  # fmt: skip
    """Every entry idea the strategy makes on ``f`` (one at a time, as the runner allows), labelled."""
    res = run(strategy, f, start=start, gate_regime=gate_regime)
    b = f.bars
    o, h, lo, c = (np.asarray(x, float) for x in (b.o, b.h, b.l, b.c))
    tf = Timeframe(f.timeframe)
    spread = slip_at = None
    if spec is not None:
        cs = costs or CostSettings()
        spread = spread_series(f.df, spec, tf, cs)
        slip = Slippage(cs, [e.time_utc for e in f.events if e.impact.value == "high"])
        slip.add(spec.symbol, f.close_time, f.ind("atr", 14))
        slip_at = slip
    regime = f.regime
    out: list[Event] = []
    for tr in res.trades:
        s = tr.signal
        if s.stop is None:
            continue
        filled = _fill(s, o, h, lo, tr.opened_at)
        if filled is None:
            continue
        j0, entry = filled
        if (entry - s.stop) * s.direction <= 0:
            continue  # gapped through the stop before filling
        exit_open = tr.closed_at + 1 if tr.reason == "exit signal" and tr.closed_at is not None else None
        target = s.targets[0] if s.targets else None
        if target is not None and (target - entry) * s.direction <= 0:
            target = None
        res_ = triple_barrier(o, h, lo, c, fill_bar=j0, entry=entry, side=s.direction, stop=s.stop, target=target,
                              exit_open=exit_open, max_bars=max_bars, pending=s.order_type != "market")  # fmt: skip
        cost = 0.0
        if spread is not None and slip_at is not None and spec is not None:
            t_open = f.df["ts_open"].iloc[j0].to_pydatetime()
            cost = (float(spread[j0]) + 2 * slip_at.points(spec, t_open)) / abs(entry - s.stop)
        out.append(Event(strategy=strategy.id, symbol=f.symbol, timeframe=f.timeframe, at=tr.opened_at,
                         time=f.close_time[tr.opened_at].to_pydatetime(), fill_bar=j0, exit_bar=res_.exit_bar,
                         exit_time=f.close_time[res_.exit_bar].to_pydatetime(), side=s.direction, entry=entry,
                         stop=s.stop, target=target, reason=res_.reason, r=res_.r, cost_r=cost,
                         regime=regime.label(tr.opened_at), signal=s))  # fmt: skip
    return out
