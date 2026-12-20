"""Run a strategy over a bar series, bar by bar, with the regime gate and a simple virtual book.

The virtual book only answers "is this strategy in a trade, and how did its last one end?": market ideas fill at the
signal bar's close, pending orders fill when a later bar trades through their price before they expire, the stop is
checked before the target inside a bar (the cautious assumption). Costs and sizing belong to the backtester (T13).
"""

from __future__ import annotations

from typing import Any

from app.analysis.regime import allows
from app.strategies.base import RunResult, Signal, Strategy, VirtualTrade
from app.strategies.context import Features, StrategyContext


def _update(tr: VirtualTrade, f: Features, t: int) -> None:
    s = tr.signal
    hi, lo = float(f.bars.h[t]), float(f.bars.l[t])
    if not tr.filled:
        if s.expires_bars is not None and t - tr.opened_at > s.expires_bars:
            tr.closed_at, tr.reason = t, "expired"
            return
        px = s.entry
        long = s.direction > 0
        hit = (lo <= px) if (s.order_type == "limit") == long else (hi >= px)
        if not hit:
            return
        tr.filled = True
    stop = s.stop
    target = s.targets[0] if s.targets else None
    if s.direction > 0:
        if stop is not None and lo <= stop:
            tr.closed_at, tr.exit_price, tr.reason = t, stop, "stop"
        elif target is not None and hi >= target:
            tr.closed_at, tr.exit_price, tr.reason = t, target, "target"
    else:
        if stop is not None and hi >= stop:
            tr.closed_at, tr.exit_price, tr.reason = t, stop, "stop"
        elif target is not None and lo <= target:
            tr.closed_at, tr.exit_price, tr.reason = t, target, "target"


def run(strategy: Strategy, f: Features, *, start: int = 0, gate_regime: bool = True) -> RunResult:
    """All signals the strategy makes from ``start`` to the last bar. Deterministic."""
    out = RunResult()
    state: dict[str, Any] = {}
    trade: VirtualTrade | None = None
    last: VirtualTrade | None = None
    for t in range(max(strategy.warmup(), start, 1), f.n):
        if trade is not None and t > trade.opened_at:
            _update(trade, f, t)
            if trade.closed_at is not None:
                last, trade = trade, None
        ctx = StrategyContext(f, t, state, trade, last)
        for s in strategy.on_bar(ctx):
            if s.kind == "exit":
                if trade is not None:
                    trade.closed_at, trade.reason = t, "exit signal"
                    trade.exit_price = s.entry if trade.filled else None
                    last, trade = trade, None
                    out.signals.append(s)
                continue
            if trade is not None:
                continue  # one idea at a time per strategy
            if gate_regime and strategy.suitable_regimes and not allows(sorted(strategy.suitable_regimes),
                                                                        f.regime, t):  # fmt: skip
                out.skipped_regime += 1
                continue
            _check(s)
            trade = VirtualTrade(s, t, filled=s.order_type == "market")
            out.trades.append(trade)
            out.signals.append(s)
    return out


def _check(s: Signal) -> None:
    """Stops and targets must sit on the right side of the entry."""
    d = s.direction
    if s.stop is not None and (s.entry - s.stop) * d <= 0:
        raise ValueError(f"{s.strategy_id}: stop {s.stop} is on the wrong side of entry {s.entry}")
    for x in s.targets:
        if (x - s.entry) * d <= 0:
            raise ValueError(f"{s.strategy_id}: target {x} is on the wrong side of entry {s.entry}")


def latest(strategy: Strategy, f: Features, *, within: int = 1, history: int = 500) -> list[Signal]:
    """Entry signals made on the last ``within`` bars (what the strategy says right now). The strategy is run over
    the last ``history`` bars only, which is enough for its own state and keeps a plan fast."""
    res = run(strategy, f, start=f.n - history)
    return [s for s in res.signals if s.kind == "entry" and s.at >= f.n - within]
