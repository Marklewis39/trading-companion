"""Benchmarks run beside every backtest (T13): buy-and-hold, and random entries with the strategy's own exits and
sizing (100 seeds). A strategy that does not beat most random-entry runs has shown no edge, whatever its return."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from app.lab.backtest.engine import BacktestConfig, Market, features_for
from app.lab.backtest.fast import FastInputs, prepare, simulate
from app.strategies import Signal, Strategy, run


@dataclass
class RandomBenchmark:
    returns: list[float] = field(default_factory=list)
    strategy_return: float = 0.0

    @property
    def median(self) -> float | None:
        return float(np.median(self.returns)) if self.returns else None

    @property
    def beaten_share(self) -> float | None:
        """Share of random runs the strategy beat (0.95 = better than 95 of 100)."""
        if not self.returns:
            return None
        return float(np.mean(np.asarray(self.returns) < self.strategy_return))

    @property
    def p_value(self) -> float | None:
        """Chance a random entry does at least as well (with the +1 correction, never exactly 0)."""
        if not self.returns:
            return None
        a = np.asarray(self.returns)
        return float((np.sum(a >= self.strategy_return) + 1) / (a.size + 1))

    def to_dict(self) -> dict[str, Any]:
        q = np.percentile(self.returns, [5, 50, 95]).tolist() if self.returns else [None] * 3
        return {"runs": len(self.returns), "p5": q[0], "median": q[1], "p95": q[2],
                "beaten_share": self.beaten_share, "p_value": self.p_value}  # fmt: skip


def buy_and_hold(market: Market, cfg: BacktestConfig) -> dict[str, Any]:
    """Price return of holding from the first tradeable bar to the end (no leverage, no costs)."""
    f = features_for(market, cfg.timeframe)
    c = f.df["close"].to_numpy(float)
    start = 0 if cfg.trade_from is None else int(f.close_time.searchsorted(cfg.trade_from))
    c = c[start:]
    if c.size < 2:
        return {"total_return": None, "max_drawdown": None}
    eq = c / c[0]
    dd = 1 - eq / np.maximum.accumulate(eq)
    return {"total_return": float(eq[-1] - 1), "max_drawdown": float(dd.max())}


def templates(strategy: Strategy, market: Market, cfg: BacktestConfig) -> tuple[list[tuple[float, float | None, int]], int, int]:  # fmt: skip
    """From the strategy's own trades: (stop distance in ATR, target in R or None, bars held)."""
    f = features_for(market, cfg.timeframe)
    start = 0 if cfg.trade_from is None else int(f.close_time.searchsorted(cfg.trade_from))
    res = run(strategy, f, start=start, gate_regime=cfg.gate_regime)
    atr = f.ind("atr", 14)
    out = []
    for tr in res.trades:
        s = tr.signal
        a = float(atr[s.at])
        if s.stop is None or not np.isfinite(a) or a <= 0:
            continue
        dist = abs(s.entry - s.stop)
        r = abs(s.targets[0] - s.entry) / dist if s.targets and dist else None
        held = (tr.closed_at - tr.opened_at) if tr.closed_at is not None else (f.n - 1 - tr.opened_at)
        out.append((dist / a, r, max(int(held), 1)))
    return out, max(strategy.warmup(), start, 15), f.n


def random_entries(strategy: Strategy, market: Market, cfg: BacktestConfig, seeds: int = 100,
                   inputs: FastInputs | None = None, strategy_return: float | None = None) -> RandomBenchmark:  # fmt: skip
    """Same number of trades, same stop distance (in ATR), same target (in R) and holding time as the strategy's
    own trades; random entry bars and sides. Uses the fast path."""
    inp = inputs or prepare(market, cfg)
    templ, first, n = templates(strategy, market, cfg)
    bench = RandomBenchmark(strategy_return=strategy_return if strategy_return is not None
                            else simulate(strategy, market, cfg, inp).total_return)  # fmt: skip
    if not templ or n - first < 10:
        return bench
    for seed in range(seeds):
        sigs = random_signals(templ, first, n, inp, market, cfg, np.random.default_rng(seed))
        bench.returns.append(simulate(sigs, market, cfg, inp).total_return)
    return bench


def random_signals(templ: list[tuple[float, float | None, int]], first: int, n: int, inp: FastInputs,
                   market: Market, cfg: BacktestConfig, rng: np.random.Generator) -> list[Signal]:  # fmt: skip
    """One random-entry run: the templates in random order, random gaps and sides, same exits."""
    c = inp.c
    sigs: list[Signal] = []
    if not templ or n - first < 10:
        return sigs
    t = first
    order = rng.permutation(len(templ))
    gaps = rng.integers(0, max(2, (n - first) // max(len(templ), 1)), size=len(templ))
    for k, g in zip(order, gaps, strict=True):
        k_atr, rr, held = templ[k]
        t += int(g)
        if t >= n - 2:
            break
        side = "buy" if rng.random() < 0.5 else "sell"
        a = float(inp.atr[t])
        if not np.isfinite(a) or a <= 0:
            continue
        e = float(c[t])
        d = k_atr * a
        stop = e - d if side == "buy" else e + d
        if stop <= 0:
            continue
        targets = [e + rr * d if side == "buy" else e - rr * d] if rr else []
        common = {"strategy_id": "random", "strategy_name": "Random entry", "symbol": market.symbol,
                  "timeframe": cfg.timeframe.value, "side": side}  # fmt: skip
        sigs.append(Signal(**common, at=t, entry=e, stop=stop, targets=[x for x in targets if x > 0]))
        t_exit = min(t + held, n - 2)
        sigs.append(Signal(**common, kind="exit", at=t_exit, entry=float(c[t_exit])))
        t = t_exit + 1
    return sigs
