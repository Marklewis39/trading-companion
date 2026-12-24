"""One call for a complete backtest: event engine, benchmarks, look-ahead check and the report document."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np

from app.lab.backtest.benchmarks import RandomBenchmark, buy_and_hold, random_entries
from app.lab.backtest.canary import replay_check
from app.lab.backtest.engine import BacktestConfig, BacktestResult, Market, run_backtest
from app.lab.backtest.fast import prepare, simulate
from app.lab.backtest.fx import with_rates
from app.lab.registry import LabRegistry
from app.lab.report import build
from app.strategies import Strategy


def backtest(strategy: Strategy, markets: Market | Sequence[Market], cfg: BacktestConfig, *, seeds: int = 100,
             check_lookahead: bool = True, registry: LabRegistry | None = None,
             source: str = "backtest") -> tuple[BacktestResult, dict[str, Any]]:  # fmt: skip
    """Run ``strategy`` on ``markets`` as one portfolio (shared account and risk rules), then the benchmarks.

    Every run is logged as a trial in ``registry`` (default: the app's ``lab.db``); there is no way to skip it,
    because the validation lab's Deflated Sharpe Ratio counts every test you looked at.

    Random entries are compared like with like: the fast path's return for the strategy against the fast path's
    returns for random entries, summed over markets."""
    mkts = [markets] if isinstance(markets, Market) else list(markets)
    mkts = with_rates(mkts, cfg.timeframe, cfg.currency)
    result = run_backtest(strategy, mkts, cfg)
    rnd = RandomBenchmark()
    per_seed = np.zeros(seeds)
    strat_fast = 0.0
    holds = []
    complete, compared = seeds > 0, 0
    for m in mkts:
        inp = prepare(m, cfg)
        mine = simulate(strategy, m, cfg, inp).total_return
        strat_fast += mine
        b = random_entries(strategy, m, cfg, seeds=seeds, inputs=inp, strategy_return=mine)
        if len(b.returns) == seeds:
            per_seed += np.asarray(b.returns)
            compared += 1
        elif mine != 0:  # traded here but could not be randomised: no fair comparison
            complete = False
        # a market the strategy never traded (often too little history) adds nothing to either side
        holds.append(buy_and_hold(m, cfg))
    if complete and compared:
        rnd = RandomBenchmark(returns=per_seed.tolist(), strategy_return=strat_fast)
    bh = [h["total_return"] for h in holds if h["total_return"] is not None]
    dds = [h["max_drawdown"] for h in holds if h["max_drawdown"] is not None]
    bench = {"random": rnd.to_dict() | {"strategy_fast_return": strat_fast},
             "buy_and_hold": {"total_return": float(np.mean(bh)) if bh else None,
                              "max_drawdown": float(np.mean(dds)) if dds else None}}  # fmt: skip
    replay = None
    if check_lookahead:
        reports = [replay_check(strategy, m, cfg.timeframe) for m in mkts]
        bad = next((r for r in reports if not r.ok), None)
        replay = (bad or reports[0]).text if reports else None
    doc = build(result, bench, replay)
    reg = registry or LabRegistry.default()
    try:
        sr = doc["metrics"].get("sharpe")
        reg.log_trial(fingerprint=result.fingerprint, strategy=strategy.id, params=dict(strategy.p),
                      symbols=[m.spec.canonical for m in mkts], timeframe=cfg.timeframe.value, start=result.start,
                      end=result.end, sharpe=sr / math.sqrt(252) if sr is not None else None, sharpe_annual=sr,
                      trades=len(result.trades), source=source)  # fmt: skip
    finally:
        if registry is None:
            reg.close()
    return result, doc
