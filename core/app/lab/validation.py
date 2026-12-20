"""Validation lab and approval gate (T14): does a strategy have a real edge on these markets after costs?

Only a strategy that passes every check below may trade beyond paper. The checks, in the order the report card
shows them:

1. Data hygiene: no look-ahead (replay test); survivorship noted for stocks.
2. Holdout: the last 25% of history is kept back and evaluated once. Its start is locked in the registry.
3. Walk-forward: optimise on N years, test on the next one, roll; only the out-of-sample (OOS) part counts.
4. Minimum sample: 100 OOS trades (30 for slow daily/weekly trend systems), 3 years, 2 market regimes.
5. After-cost edge: OOS expectancy > 0 R and profit factor > 1.15 after spread, commission, swaps, slippage.
6. Cost stress: still profitable with all costs doubled.
7. Beats random: OOS Sharpe above the 95th percentile of random entries with the same exits.
8. Deflated Sharpe Ratio >= 0.95, given every trial in the registry.
9. Probability of Backtest Overfitting < 0.2 when parameters were optimised.
10. Parameter robustness: +-20% on each setting keeps the OOS Sharpe at half the chosen one or better.
11. Cross-market sanity: related markets do not collapse.
12. Paper trading: 30 days or 20 trades, results inside the backtest's 5-95% band.
13. Event sensitivity (reported): results within 2 h of high-impact news against the rest.
14. Strategies that read news with an AI model are judged on forward data only.

Everything runs on the fast path (``app.lab.backtest.fast``), which matches the event engine trade for trade on
one market. Several markets are combined with equal weight (the average of their daily returns).
"""

from __future__ import annotations

import hashlib
import html
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from app.domain import AssetClass
from app.lab import stats
from app.lab.backtest.benchmarks import random_signals, templates
from app.lab.backtest.canary import replay_check
from app.lab.backtest.engine import BacktestConfig, Market, code_version, data_version, features_for
from app.lab.backtest.fast import (
    FastInputs,
    FastResult,
    prepare,
    signal_arrays,
    simulate_arrays,
    strategy_signals,
)
from app.lab.backtest.fx import with_rates
from app.lab.registry import REVALIDATE_AFTER, Approval, ApprovalStatus, LabRegistry
from app.lab.report import _CSS, _line_svg, _num, _pct
from app.news.events import Impact
from app.strategies import Strategy
from app.strategies.base import Param
from app.strategies.status import Status, StatusStore

Arr = np.ndarray[Any, np.dtype[np.float64]]
SLOW_FAMILIES = frozenset({"trend", "carry"})
REGIMES = ("trend_up", "trend_down", "range", "chaotic")
RELATED: dict[str, tuple[str, ...]] = {
    "EURUSD": ("GBPUSD", "AUDUSD"), "GBPUSD": ("EURUSD",), "AUDUSD": ("NZDUSD", "EURUSD"), "NZDUSD": ("AUDUSD",),
    "USDJPY": ("EURJPY",), "USDCHF": ("EURCHF", "EURUSD"), "USDCAD": ("AUDUSD",),
    "XAUUSD": ("XAGUSD",), "XAGUSD": ("XAUUSD",),
    "US30": ("US500", "NAS100"), "US500": ("US30", "NAS100"), "NAS100": ("US500",), "GER40": ("US500",),
    "USOIL": ("UKOIL",), "UKOIL": ("USOIL",),
    "BTC/USDT": ("ETH/USDT",), "ETH/USDT": ("BTC/USDT",), "SOL/USDT": ("ETH/USDT",),
}  # fmt: skip


def related_symbols(symbols: Sequence[str]) -> list[str]:
    """Markets that should behave alike (EURUSD -> GBPUSD), not already in ``symbols``."""
    out: list[str] = []
    for s in symbols:
        for r in RELATED.get(s.upper(), ()):
            if r not in symbols and r not in out:
                out.append(r)
    return out


@dataclass(frozen=True)
class ValidationSettings:
    holdout_share: float = 0.25
    max_configs: int = 48
    optimise: bool = True
    min_trades: int = 100
    min_trades_slow: int = 30
    min_years: float = 3.0
    min_regimes: int = 2
    min_profit_factor: float = 1.15
    cost_stress: float = 2.0
    min_dsr: float = 0.95
    max_pbo: float = 0.2
    neighbour_step: float = 0.2
    plateau: float = 0.5
    seeds: int = 100
    paper_days: int = 30
    paper_trades: int = 20
    event_window: timedelta = timedelta(hours=2)
    haircut: float = 0.5  # McLean & Pontiff: published anomalies lose about half their edge
    check_lookahead: bool = True


@dataclass(frozen=True)
class PaperTrade:
    closed_at: datetime
    net: float
    risk: float | None  # money at risk when placed (for R); None when unknown


@dataclass
class Item:
    n: int
    key: str
    title: str
    level: str  # green | amber | red
    text: str
    blocks: bool = True  # a red here stops approval

    def to_dict(self) -> dict[str, Any]:
        return {"n": self.n, "key": self.key, "title": self.title, "level": self.level, "text": self.text,
                "blocks": self.blocks}  # fmt: skip


# ------------------------------------------------------------------------------------------------ configurations


def _numeric(p: Param) -> bool:
    return (not p.choices and not isinstance(p.default, bool) and isinstance(p.default, (int, float))
            and p.low is not None and p.high is not None)  # fmt: skip


def _cast(p: Param, v: float) -> Any:
    v = min(max(v, float(p.low if p.low is not None else v)), float(p.high if p.high is not None else v))
    return round(v) if isinstance(p.default, int) else round(v, 4)


def grid(strategy: Strategy, max_configs: int = 48) -> list[dict[str, Any]]:
    """Settings to try: every choice, true/false, and low / middle / high / default for numbers. The strategy's
    current settings come first. Capped at ``max_configs`` by a seeded sample."""
    axes: list[tuple[str, list[Any]]] = []
    for p in strategy.params:
        cur = strategy.p[p.name]
        if p.choices:
            vals = list(p.choices)
        elif isinstance(p.default, bool):
            vals = [cur, not cur]
        elif _numeric(p):
            lo, hi = float(p.low or 0), float(p.high or 0)
            vals = [cur] + [_cast(p, x) for x in (lo, (lo + hi) / 2, hi)]
        else:
            vals = [cur]
        uniq: list[Any] = []
        for v in [cur, *vals]:
            if v not in uniq:
                uniq.append(v)
        axes.append((p.name, uniq))
    combos: list[dict[str, Any]] = [{}]
    for name, vals in axes:
        combos = [c | {name: v} for c in combos for v in vals]
    first, rest = combos[0], combos[1:]
    if len(combos) > max_configs:
        rng = np.random.default_rng(0)
        idx = sorted(rng.choice(len(rest), size=max_configs - 1, replace=False).tolist())
        rest = [rest[i] for i in idx]
    return [first, *rest]


def neighbours(strategy: Strategy, center: dict[str, Any], step: float) -> list[dict[str, Any]]:
    """Each number setting moved by +-``step`` (20%), one at a time, inside its allowed range."""
    out = []
    for p in strategy.params:
        if not _numeric(p):
            continue
        v = center[p.name]
        for k in (1 - step, 1 + step):
            nv = _cast(p, v * k)
            if nv != v:
                out.append(center | {p.name: nv})
    return out


def _make(strategy: Strategy, params: dict[str, Any]) -> Strategy:
    try:
        return type(strategy)(**params)
    except TypeError:  # a compiled user plan: its settings live in the plan, not the constructor
        return strategy


# ------------------------------------------------------------------------------------------------ simulation


@dataclass
class _Mkt:
    market: Market
    inp: FastInputs
    inp_stress: FastInputs | None
    close_days: pd.DatetimeIndex  # naive calendar day of each bar's close
    open_times: pd.DatetimeIndex  # tz-aware bar opens


@dataclass
class _Run:
    """One configuration on one market."""

    arrays: tuple[Arr, Arr, Arr, Arr, Arr, Arr, Arr]
    res: FastResult
    daily: pd.Series


def _daily(eq: Arr, days: pd.DatetimeIndex, start_balance: float) -> pd.Series:
    s = pd.Series(eq, index=days).groupby(level=0).last()
    prev = s.shift(1)
    prev.iloc[0] = start_balance
    return s / prev - 1


class _Sim:
    def __init__(self, strategy: Strategy, markets: Sequence[Market], cfg: BacktestConfig,
                 stress: float) -> None:  # fmt: skip
        self.strategy, self.cfg = strategy, cfg
        self.cfg_stress = replace(cfg, costs=replace(cfg.costs, multiple=cfg.costs.multiple * stress))
        self.mk: list[_Mkt] = []
        for m in markets:
            f = features_for(m, cfg.timeframe)
            inp = prepare(m, cfg)
            self.mk.append(_Mkt(m, inp, None, pd.DatetimeIndex(f.close_time).tz_convert(None).normalize(),
                                pd.DatetimeIndex(inp.times)))  # fmt: skip
        self._cache: dict[tuple[str, int], _Run] = {}
        self._stress: dict[tuple[str, int], _Run] = {}

    @staticmethod
    def key(params: dict[str, Any]) -> str:
        return json.dumps(params, sort_keys=True, default=str)

    def run(self, params: dict[str, Any], i: int) -> _Run:
        k = (self.key(params), i)
        if k not in self._cache:
            mk = self.mk[i]
            sigs = strategy_signals(_make(self.strategy, params), mk.market, self.cfg)
            arrs = signal_arrays(sigs, len(mk.inp.o), mk.inp, mk.market)
            res = simulate_arrays(arrs, self.cfg, mk.inp)
            self._cache[k] = _Run(arrs, res, _daily(res.equity, mk.close_days, float(self.cfg.start_balance)))
        return self._cache[k]

    def stressed(self, params: dict[str, Any], i: int) -> _Run:
        k = (self.key(params), i)
        if k in self._stress:
            return self._stress[k]
        mk = self.mk[i]
        if mk.inp_stress is None:
            mk.inp_stress = prepare(mk.market, self.cfg_stress)
        base = self.run(params, i)
        res = simulate_arrays(base.arrays, self.cfg_stress, mk.inp_stress)
        self._stress[k] = _Run(
            base.arrays, res, _daily(res.equity, mk.close_days, float(self.cfg.start_balance))
        )
        return self._stress[k]

    def daily(self, params: dict[str, Any], stressed: bool = False) -> pd.Series:
        """Equal-weight portfolio: the average of the markets' daily returns."""
        runs = [self.stressed(params, i) if stressed else self.run(params, i) for i in range(len(self.mk))]
        return pd.concat([r.daily for r in runs], axis=1).fillna(0.0).mean(axis=1).sort_index()

    def trades(self, params: dict[str, Any], a: pd.Timestamp, b: pd.Timestamp,
               stressed: bool = False) -> list[dict[str, Any]]:  # fmt: skip
        """Trades of this configuration that were filled between days ``a`` (inclusive) and ``b`` (exclusive)."""
        out = []
        for i, mk in enumerate(self.mk):
            r = (self.stressed(params, i) if stressed else self.run(params, i)).res
            if r.entry_bar is None or r.exit_bar is None:
                continue
            rr = r.r
            last = len(mk.open_times) - 1
            for k in range(r.trades):
                t_in = mk.open_times[int(r.entry_bar[k])]
                day = t_in.tz_convert(None).normalize()
                if a <= day < b:
                    out.append({"symbol": mk.market.symbol, "entry": t_in,
                                "exit": mk.open_times[min(int(r.exit_bar[k]), last)],
                                "net": float(r.nets[k]), "r": float(rr[k])})  # fmt: skip
        return out


def _sharpe_annual(r: pd.Series | Arr, periods: int) -> float:
    return stats.annual(stats.sharpe(np.asarray(r, float)), periods)


def _trade_stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
    rs = np.array([t["r"] for t in trades], float)
    wins, losses = rs[rs > 0].sum(), -rs[rs < 0].sum()
    return {"trades": int(rs.size), "expectancy_r": float(rs.mean()) if rs.size else None,
            "profit_factor": float(wins / losses) if losses > 0 else (None if wins == 0 else math.inf),
            "win_rate": float((rs > 0).mean()) if rs.size else None}  # fmt: skip


def _ret_stats(r: pd.Series, periods: int) -> dict[str, Any]:
    if r.empty:
        return {"total_return": None, "cagr": None, "sharpe": None, "max_drawdown": None, "years": 0.0}
    eq = (1 + r).cumprod()
    years = max((r.index[-1] - r.index[0]).days / 365.25, 1 / 365.25)
    dd = float((1 - eq / eq.cummax()).max())
    total = float(eq.iloc[-1] - 1)
    return {"total_return": total, "cagr": float((1 + total) ** (1 / years) - 1) if total > -1 else -1.0,
            "sharpe": _sharpe_annual(r, periods), "max_drawdown": dd, "years": years}  # fmt: skip


# ------------------------------------------------------------------------------------------------ the lab


def validate(strategy: Strategy, markets: Market | Sequence[Market], cfg: BacktestConfig, *,
             registry: LabRegistry, related: Sequence[Market] = (), paper: Sequence[PaperTrade] = (),
             settings: ValidationSettings | None = None, status: StatusStore | None = None,
             now: datetime | None = None) -> dict[str, Any]:  # fmt: skip
    """Run the whole checklist and record the outcome. Returns the report document (see :func:`to_html`)."""
    st = settings or ValidationSettings()
    now = now or datetime.now(UTC)
    mkts = [markets] if isinstance(markets, Market) else list(markets)
    mkts = with_rates(mkts, cfg.timeframe, cfg.currency)
    symbols = [m.spec.canonical for m in mkts]
    tf = cfg.timeframe.value
    sim = _Sim(strategy, mkts, cfg, st.cost_stress)
    periods = 365 if all(m.spec.is_24_7 for m in mkts) else stats.ANNUAL
    configs = grid(strategy, st.max_configs) if st.optimise and strategy.params else [dict(strategy.p)]
    items: list[Item] = []
    notes: list[str] = []

    # all configurations, same dates
    mat = pd.concat({sim.key(c): sim.daily(c) for c in configs}, axis=1).fillna(0.0).sort_index()
    first = _first_trading_day(sim, cfg, strategy)
    mat = mat[mat.index >= first]
    if len(mat) < 60:
        raise ValueError("not enough history to validate: need at least 60 trading days after the warm-up")
    start, end = mat.index[0], mat.index[-1]
    hold_key = f"{strategy.id}|{','.join(sorted(symbols))}|{tf}"
    lock = registry.holdout(hold_key)
    if lock is not None:  # locked at the first validation
        h_start = pd.Timestamp(lock["start"])
        h_start = (h_start.tz_convert(None) if h_start.tzinfo else h_start).normalize()
    else:
        h_start = mat.index[int(len(mat) * (1 - st.holdout_share))]
    pre, hold = mat[mat.index < h_start], mat[mat.index >= h_start]

    # walk-forward windows on the pre-holdout part
    span = (pre.index[-1] - pre.index[0]).days / 365.25 if len(pre) > 1 else 0.0
    test_y, train_y = (1.0, 3.0) if span >= 6 else (span / 6, span / 2)
    windows: list[dict[str, Any]] = []
    oos_parts: list[pd.Series] = []
    oos_stress: list[pd.Series] = []
    oos_trades: list[dict[str, Any]] = []
    stress_trades: list[dict[str, Any]] = []
    chosen: list[dict[str, Any]] = []
    if test_y * 365.25 >= 20:
        a = pre.index[0] + pd.Timedelta(days=round(train_y * 365.25))
        while a < h_start:
            b = min(a + pd.Timedelta(days=round(test_y * 365.25)), h_start)
            train = pre[(pre.index >= a - pd.Timedelta(days=round(train_y * 365.25))) & (pre.index < a)]
            scores = [_sharpe_annual(train[sim.key(c)], periods) for c in configs]
            best = configs[int(np.argmax(scores))]
            chosen.append(best)
            part = pre[(pre.index >= a) & (pre.index < b)][sim.key(best)]
            oos_parts.append(part)
            sp = sim.daily(best, stressed=True)
            oos_stress.append(sp[(sp.index >= a) & (sp.index < b)])
            tr = sim.trades(best, a, b)
            oos_trades += tr
            stress_trades += sim.trades(best, a, b, stressed=True)
            windows.append({"train_from": (a - pd.Timedelta(days=round(train_y * 365.25))).date().isoformat(),
                            "test_from": a.date().isoformat(), "test_to": b.date().isoformat(), "params": best,
                            "train_sharpe": float(max(scores)), "test_sharpe": _sharpe_annual(part, periods),
                            "test_return": float((1 + part).prod() - 1), "trades": len(tr)})  # fmt: skip
            a = b
    oos = pd.concat(oos_parts).sort_index() if oos_parts else pd.Series(dtype=float)
    stress = pd.concat(oos_stress).sort_index() if oos_stress else pd.Series(dtype=float)
    oos_mask = mat.index.isin(oos.index)
    o_ret, o_tr = _ret_stats(oos, periods), _trade_stats(oos_trades)

    # the final settings: best over all pre-holdout data; trials logged
    final = configs[int(np.argmax([_sharpe_annual(pre[sim.key(c)], periods) for c in configs]))]
    final_strategy = _make(strategy, final)
    code = code_version() + f"/{strategy.id}@{strategy.version}"
    data = {m.spec.canonical: data_version(m.df) for m in mkts}
    fps = []
    for c in configs:
        body = {"strategy": strategy.id, "version": strategy.version, "params": c, "data": data, "code": code,
                "timeframe": tf, "costs": cfg.costs.describe(), "risk": cfg.risk.model_dump(mode="json"),
                "from": str(start), "holdout": str(h_start)}  # fmt: skip
        fp = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:20]
        r = pre[sim.key(c)].to_numpy()
        fps.append(fp)
        registry.log_trial(fingerprint=fp, strategy=strategy.id, params=c, symbols=symbols, timeframe=tf,
                           start=start.to_pydatetime(), end=h_start.to_pydatetime(), sharpe=stats.sharpe(r),
                           sharpe_annual=_sharpe_annual(r, periods),
                           trades=len(sim.trades(c, start, h_start)), source="validation")  # fmt: skip
    fingerprint = hashlib.sha256("".join(fps).encode()).hexdigest()[:20]

    # 1. data hygiene
    stocks = any(m.spec.asset_class is AssetClass.STOCK for m in mkts)
    if st.check_lookahead:
        reports = [replay_check(final_strategy, m, cfg.timeframe) for m in mkts]
        leak = next((r for r in reports if not r.ok), None)
        if leak is not None:
            items.append(Item(1, "data", "Clean data, no peeking", "red", leak.text))
        else:
            items.append(Item(1, "data", "Clean data, no peeking", "amber" if stocks else "green",
                              "No look-ahead: replaying on cut-off history gives the same signals." + (" Stocks: only today's listed companies are in the data, "
                                                        "which flatters results." if stocks else "")))  # fmt: skip
    else:
        items.append(Item(1, "data", "Clean data, no peeking", "amber", "Look-ahead check skipped.", False))

    # 2. holdout (evaluated once)
    h_tr = _trade_stats(sim.trades(final, h_start, end + pd.Timedelta(days=1)))
    h_ret = _ret_stats(hold[sim.key(final)], periods)
    h_result = {"from": h_start.date().isoformat(), "to": end.date().isoformat(), **h_ret, **h_tr}
    if lock is None:
        registry.lock_holdout(hold_key, h_start.to_pydatetime(), final, code, h_result)
        reused = False
    else:
        reused = lock["params"] != json.loads(json.dumps(final, default=str)) or lock["code"] != code
        if reused:
            registry.lock_holdout(hold_key, h_start.to_pydatetime(), final, code, h_result)
    h_ok = (h_ret["total_return"] or 0) > 0 and (h_tr["expectancy_r"] or 0) > 0
    if reused and lock is not None:
        items.append(Item(2, "holdout", "Kept-back test, used once", "red",
                          f"The kept-back data from {h_start.date()} was already used on {lock['used_at'].date()} with "
                          "other settings or code, so it no longer tells the truth. A clean test needs new data."))  # fmt: skip
    else:
        items.append(Item(2, "holdout", "Kept-back test, used once", "green" if h_ok else "red",
                          f"Last {round(st.holdout_share * 100)}% of history ({h_start.date()} to {end.date()}), never "
                          f"used for choosing settings: return {_pct(h_ret['total_return'])}, "
                          f"{h_tr['trades']} trades, expectancy {_num(h_tr['expectancy_r'])} R."))  # fmt: skip

    # 3. walk-forward
    if not windows:
        items.append(Item(3, "walk_forward", "Walk-forward test", "red",
                          "Not enough history before the kept-back part for even one train/test window."))  # fmt: skip
    else:
        good = sum(1 for w in windows if w["test_return"] > 0)
        items.append(Item(3, "walk_forward", "Walk-forward test",
                          "green" if (o_ret["total_return"] or 0) > 0 else "red",
                          f"{len(windows)} windows (choose settings on {train_y:.1f} years, test on the next "
                          f"{test_y:.1f}): out-of-sample return {_pct(o_ret['total_return'])}, Sharpe "
                          f"{_num(o_ret['sharpe'])}; {good} of {len(windows)} test years made money."))  # fmt: skip

    # 4. minimum sample
    slow = strategy.family in SLOW_FAMILIES and tf in ("D1", "W1")
    need = st.min_trades_slow if slow else st.min_trades
    regimes = _regimes(sim, oos.index)
    n_reg = sum(1 for v in regimes.values() if v >= 0.05)
    short = []
    if o_tr["trades"] < need:
        short.append(f"{o_tr['trades']} out-of-sample trades (need {need})")
    if o_ret["years"] < st.min_years:
        short.append(f"{o_ret['years']:.1f} years tested (need {st.min_years:.0f})")
    if n_reg < st.min_regimes:
        short.append(f"{n_reg} market regime(s) seen (need {st.min_regimes})")
    flag = " Slow trend system: 30 trades accepted." if slow and o_tr["trades"] < st.min_trades else ""
    items.append(Item(4, "sample", "Enough evidence", "red" if short else ("amber" if slow and o_tr["trades"] < st.min_trades else "green"),
                      ("Too little evidence: " + "; ".join(short) + ".") if short else
                      f"{o_tr['trades']} trades over {o_ret['years']:.1f} years in {n_reg} regimes "
                      f"({', '.join(k.replace('_', ' ') for k, v in regimes.items() if v >= 0.05)}).{flag}"))  # fmt: skip

    # 5. after-cost edge
    e, pf = o_tr["expectancy_r"], o_tr["profit_factor"]
    edge = e is not None and e > 0 and pf is not None and pf > st.min_profit_factor
    items.append(Item(5, "edge", "Makes money after costs", "green" if edge else "red",
                      f"Out of sample, after spread, commission, swaps and slippage: {_num(e)} R per trade, "
                      f"profit factor {_num(pf)} (needs above 0 R and {st.min_profit_factor})."))  # fmt: skip

    # 6. cost stress
    s_ret, s_tr = _ret_stats(stress, periods), _trade_stats(stress_trades)
    robust_cost = (s_ret["total_return"] or 0) > 0 and (s_tr["expectancy_r"] or 0) > 0
    items.append(Item(6, "costs", "Survives double costs", "green" if robust_cost else "red",
                      f"With every cost doubled: return {_pct(s_ret['total_return'])}, {_num(s_tr['expectancy_r'])} R "
                      "per trade." + ("" if robust_cost else " Cost-fragile: a wider spread or a worse broker wipes it out.")))  # fmt: skip

    # 7. beats random
    rnd = _random_sharpes(sim, final_strategy, oos_mask, mat.index, st.seeds, periods)
    p95 = float(np.percentile(rnd, 95)) if rnd else math.nan
    beat = bool(rnd) and (o_ret["sharpe"] or -math.inf) > p95
    items.append(Item(7, "random", "Better than random entries", "green" if beat else "red",
                      (f"Out-of-sample Sharpe {_num(o_ret['sharpe'])} against {len(rnd)} random-entry runs with the "
                       f"same exits: their 95th percentile is {_num(p95)}.") if rnd else
                      "No trades to compare with random entries."))  # fmt: skip

    # 8. deflated Sharpe
    n_trials = registry.trial_count(strategy.id, tf)
    srs = registry.trial_sharpes(strategy.id, tf)
    var = float(np.var(srs, ddof=1)) if len(srs) > 1 else 0.0
    best_r = pre[sim.key(final)].to_numpy()
    d, bench_sr = stats.dsr(best_r, n_trials, var)
    mtrl = stats.min_track_record(best_r, bench_sr)
    items.append(Item(8, "dsr", "Not luck from many tries", "green" if d >= st.min_dsr else "red",
                      f"Deflated Sharpe {d:.2f} (needs {st.min_dsr}) after {n_trials} trial(s) of this strategy on "
                      f"{tf}: the best settings' Sharpe {_num(stats.annual(stats.sharpe(best_r), periods))} against "
                      f"{_num(stats.annual(bench_sr, periods))} that luck alone would give."))  # fmt: skip

    # 9. probability of backtest overfitting
    if len(configs) > 1:
        p, _ = stats.pbo(pre.to_numpy())
        ok = math.isfinite(p) and p < st.max_pbo
        items.append(Item(9, "pbo", "Settings not over-tuned", "green" if ok else "red",
                          f"Chance the tuned settings were overfit: {p:.0%} (needs below {st.max_pbo:.0%}), "
                          f"from {len(configs)} settings tried." if math.isfinite(p) else "Too little data to measure."))  # fmt: skip
    else:
        p = math.nan
        items.append(Item(9, "pbo", "Settings not over-tuned", "green", "No settings were tuned.", False))

    # 10. parameter robustness
    near = neighbours(strategy, final, st.neighbour_step)
    centre = _sharpe_annual(sim.daily(final).reindex(mat.index, fill_value=0.0)[oos_mask], periods) \
        if oos_mask.any() else 0.0  # fmt: skip
    near_s = [
        (n, _sharpe_annual(sim.daily(n).reindex(mat.index, fill_value=0.0)[oos_mask], periods)) for n in near
    ]
    if not near:
        items.append(
            Item(10, "plateau", "Small changes keep working", "green", "No number settings to vary.", False)
        )
    else:
        worst = min(s for _, s in near_s)
        ok = centre > 0 and worst >= st.plateau * centre
        items.append(Item(10, "plateau", "Small changes keep working", "green" if ok else "red",
                          f"Each setting moved {st.neighbour_step:.0%} either way: worst Sharpe {_num(worst)} against "
                          f"{_num(centre)} for the chosen settings (needs at least half)."))  # fmt: skip

    # 11. cross-market sanity
    rel = _related(strategy, final, related, cfg, periods)
    if not rel:
        items.append(Item(11, "cross_market", "Works on similar markets", "amber",
                          "Not checked: no related market data loaded.", False))  # fmt: skip
    else:
        med = float(np.median(list(rel.values())))
        level = "green" if med > 0 else ("amber" if med > -0.3 else "red")
        items.append(Item(11, "cross_market", "Works on similar markets", level,
                          "Same settings elsewhere: " + ", ".join(f"{k} Sharpe {_num(v)}" for k, v in rel.items())
                          + ("." if level != "red" else ". It collapses there, so the edge may be a fluke of one market.")))  # fmt: skip

    # 12. paper trading
    oos_r = np.array([t["r"] for t in oos_trades], float)
    items.append(_paper_item(paper, oos_r, now, st))

    # 13. event sensitivity (reported only)
    ev_item, event_sensitive = _event_item(mkts, oos_trades, st)
    items.append(ev_item)

    # 14. forward-only strategies
    if getattr(strategy, "forward_only", False):
        items.append(Item(14, "forward", "Forward data only", "red",
                          "This strategy reads news with an AI model, which may already know the history: it is judged "
                          "only on trades after it was installed (paper trading)."))  # fmt: skip

    # decision
    reds = [i for i in items if i.level == "red" and i.blocks and i.key != "paper"]
    paper_item = next(i for i in items if i.key == "paper")
    if reds or paper_item.level == "red":
        status_ = ApprovalStatus.EXPERIMENTAL
        bad = reds or [paper_item]
        verdict = (
            "Not approved: "
            + "; ".join(i.title.lower() for i in bad[:3])
            + (" and more." if len(bad) > 3 else ".")
        )
        level = "bad"
    elif paper_item.level == "amber":
        status_ = ApprovalStatus.PAPER
        verdict = "Passed the history checks. Paper-trade it to finish: " + paper_item.text
        level = "mixed"
    else:
        status_ = ApprovalStatus.APPROVED
        verdict = "Passed every check. It may trade live within your autonomy settings."
        level = "good"

    haircut = st.haircut if not strategy.id.startswith("user:") else 1.0
    expect = {"haircut": haircut, "sharpe": (o_ret["sharpe"] or 0) * haircut,
              "cagr": (o_ret["cagr"] or 0) * haircut, "expectancy_r": (e or 0) * haircut}  # fmt: skip
    if haircut < 1:
        notes.append("Expected live results are half the out-of-sample ones: published strategies lose about half "
                     "their edge once widely known (McLean & Pontiff).")  # fmt: skip
    if event_sensitive:
        notes.append(
            "Results are clearly worse around high-impact news: the news filter will pause it around releases."
        )
    notes.append("Funding history for crypto perpetuals is not loaded; spread and slippage are estimates.")
    cost_profile = hashlib.sha256(json.dumps(cfg.costs.describe(), sort_keys=True).encode()).hexdigest()[:8]
    metrics = {"oos": o_ret | o_tr, "holdout": h_result, "stress": s_ret | s_tr, "dsr": d, "pbo": p,
               "trials": n_trials, "random_p95": p95, "expected_drawdown_r": stats.drawdown_r(oos_r),
               "oos_r": oos_r[-1000:].tolist(), "event_sensitive": event_sensitive, "expect": expect}  # fmt: skip
    approval = Approval(strategy=strategy.id, version=str(strategy.version), symbols=symbols, timeframe=tf,
                        cost_profile=cost_profile, status=status_, params=final, metrics=metrics,
                        validated_at=now, expires=now + REVALIDATE_AFTER, reason=verdict)  # fmt: skip
    registry.save_approval(approval)
    if status is not None:
        sync_status(registry, status, strategy.id, now)
    eq = (1 + oos).cumprod().tolist() if len(oos) else []
    return {"kind": "validation", "strategy": strategy.info(), "symbols": symbols, "timeframe": tf,
            "start": start.date().isoformat(), "end": end.date().isoformat(), "holdout_from": h_start.date().isoformat(),
            "status": status_.value, "verdict": {"level": level, "text": verdict},
            "items": [i.to_dict() for i in items], "params": final, "configs_tried": len(configs),
            "windows": windows, "metrics": {k: v for k, v in metrics.items() if k != "oos_r"},
            "mtrl_years": mtrl / periods if math.isfinite(mtrl) else None, "regimes": regimes,
            "neighbours": [{"params": n, "sharpe": s} for n, s in near_s], "related": rel,
            "oos_equity": eq, "notes": notes, "fingerprint": fingerprint, "approval": approval.to_dict(),
            "event_sensitive": event_sensitive}  # fmt: skip


def _first_trading_day(sim: _Sim, cfg: BacktestConfig, strategy: Strategy) -> pd.Timestamp:
    if cfg.trade_from is not None:
        return pd.Timestamp(cfg.trade_from).tz_convert(None).normalize()
    w = strategy.warmup()
    days = [mk.close_days[min(w, len(mk.close_days) - 1)] for mk in sim.mk]
    return min(days)


def _regimes(sim: _Sim, days: pd.DatetimeIndex) -> dict[str, float]:
    counts = dict.fromkeys(REGIMES, 0)
    total = 0
    want = set(days)
    for mk in sim.mk:
        rs = features_for(mk.market, sim.cfg.timeframe).regime
        for t, day in enumerate(mk.close_days):
            if day in want:
                lab = rs.label(t)
                total += 1
                if lab in counts:
                    counts[lab] += 1
    return {k: v / total for k, v in counts.items()} if total else dict.fromkeys(REGIMES, 0.0)


def _random_sharpes(sim: _Sim, strategy: Strategy, mask: Any, index: pd.DatetimeIndex, seeds: int,
                    periods: int) -> list[float]:  # fmt: skip
    if not np.any(mask):
        return []
    temps = [templates(strategy, mk.market, sim.cfg) for mk in sim.mk]
    if not any(t[0] for t in temps):
        return []
    out = []
    for seed in range(seeds):
        rng = np.random.default_rng(seed)
        parts = []
        for mk, (templ, first, n) in zip(sim.mk, temps, strict=True):
            sigs = random_signals(templ, first, n, mk.inp, mk.market, sim.cfg, rng)
            res = simulate_arrays(signal_arrays(sigs, len(mk.inp.o), mk.inp, mk.market), sim.cfg, mk.inp)
            parts.append(_daily(res.equity, mk.close_days, float(sim.cfg.start_balance)))
        port = pd.concat(parts, axis=1).fillna(0.0).mean(axis=1).reindex(index, fill_value=0.0)
        out.append(_sharpe_annual(port[mask], periods))
    return out


def _related(strategy: Strategy, params: dict[str, Any], related: Sequence[Market], cfg: BacktestConfig,
             periods: int) -> dict[str, float]:  # fmt: skip
    out = {}
    for m in related:
        try:
            sim = _Sim(strategy, [m], cfg, 1.0)
            r = sim.daily(params)
            first = _first_trading_day(sim, cfg, strategy)
            out[m.spec.canonical] = _sharpe_annual(r[r.index >= first], periods)
        except (ValueError, IndexError, KeyError):
            continue
    return out


def _paper_item(paper: Sequence[PaperTrade], oos_r: Arr, now: datetime, st: ValidationSettings) -> Item:
    n = len(paper)
    days = (now - min(t.closed_at for t in paper)).days if paper else 0
    if n < st.paper_trades and days < st.paper_days:
        more = []
        if n < st.paper_trades:
            more.append(f"{st.paper_trades - n} more trades")
        more.append(f"{max(st.paper_days - days, 0)} more days")
        return Item(12, "paper", "Paper-trading results", "amber",
                    f"{n} paper trade(s) so far: needs {' or '.join(more)}.")  # fmt: skip
    rs = [t.net / t.risk for t in paper if t.risk]
    if not rs or oos_r.size == 0:
        return Item(12, "paper", "Paper-trading results", "amber",
                    "Paper trades have no recorded risk, so they cannot be compared yet.")  # fmt: skip
    band = stats.bootstrap_bands(oos_r, len(rs))
    total = float(np.sum(rs))
    inside = band["sum_p5"] <= total <= band["sum_p95"] or total > band["sum_p95"]
    return Item(12, "paper", "Paper-trading results", "green" if inside else "red",
                f"{len(rs)} paper trades made {total:+.1f} R; the backtest's 5-95% range for that many trades is "
                f"{band['sum_p5']:+.1f} to {band['sum_p95']:+.1f} R.")  # fmt: skip


def _event_item(
    mkts: Sequence[Market], trades: list[dict[str, Any]], st: ValidationSettings
) -> tuple[Item, bool]:
    events = sorted(pd.Timestamp(e.time_utc).as_unit("ns").value for m in mkts for e in m.events
                    if e.impact is Impact.HIGH)  # fmt: skip
    if not events or not trades:
        return Item(13, "events", "Around big news", "green",
                    "No news calendar for this period: not measured.", False), False  # fmt: skip
    ev = np.array(events, np.int64)
    w = int(st.event_window.total_seconds() * 1e9)
    inside: list[float] = []
    outside: list[float] = []
    for t in trades:
        x = pd.Timestamp(t["entry"]).as_unit("ns").value
        j = int(np.searchsorted(ev, x - w))
        (inside if j < ev.size and ev[j] <= x + w else outside).append(t["r"])
    tstat = stats.welch_t(np.array(inside), np.array(outside))
    sensitive = len(inside) >= 10 and tstat <= -1.65
    text = (f"{len(inside)} trades started within {st.event_window.total_seconds() / 3600:.0f} h of high-impact news "
            f"({_num(float(np.mean(inside)) if inside else None)} R each) and {len(outside)} away from it "
            f"({_num(float(np.mean(outside)) if outside else None)} R).")  # fmt: skip
    if sensitive:
        text += " Clearly worse around news: it will be paused around releases."
    return Item(13, "events", "Around big news", "amber" if sensitive else "green", text, False), sensitive


# ------------------------------------------------------------------------------------------------ status


def sync_status(
    registry: LabRegistry, store: StatusStore, strategy_id: str, now: datetime | None = None
) -> Status:
    """Make the execution engine's gate match the approvals: live only on markets with an approval in date."""
    now = now or datetime.now(UTC)
    live = [a for a in registry.approvals(strategy_id)
            if a.status is ApprovalStatus.APPROVED and a.expires > now]  # fmt: skip
    if live:
        store.set(strategy_id, Status.APPROVED, by="validation_lab",
                  markets=sorted({s for a in live for s in a.symbols}))  # fmt: skip
        return Status.APPROVED
    if store.get(strategy_id) is Status.APPROVED:
        store.set(strategy_id, Status.PAPER, by="validation_lab")
    return store.get(strategy_id)


# ------------------------------------------------------------------------------------------------ report


def summary(doc: dict[str, Any]) -> dict[str, Any]:
    keep = ("strategy", "symbols", "timeframe", "start", "end", "status", "verdict", "items", "params", "fingerprint",
            "report", "event_sensitive")  # fmt: skip
    out = {k: doc[k] for k in keep if k in doc}
    out["strategy"] = {"id": doc["strategy"]["id"], "name": doc["strategy"]["name"]}
    o = doc["metrics"]["oos"]
    out["numbers"] = {"oos_return": o.get("total_return"), "oos_sharpe": o.get("sharpe"), "trades": o.get("trades"),
                      "expectancy_r": o.get("expectancy_r"), "dsr": doc["metrics"].get("dsr"),
                      "pbo": doc["metrics"].get("pbo"), "trials": doc["metrics"].get("trials"),
                      "expected_sharpe": doc["metrics"]["expect"]["sharpe"]}  # fmt: skip
    return out


_DOT = {"green": "#1f9d55", "amber": "#d69e2e", "red": "#d64545"}


def to_html(doc: dict[str, Any]) -> str:
    esc = html.escape
    v, m = doc["verdict"], doc["metrics"]
    o, h = m["oos"], m["holdout"]
    rows = "".join(
        f"<tr><td><span style='color:{_DOT[i['level']]};font-size:18px'>&#9679;</span></td><td>{i['n']}</td>"
        f"<td><b>{esc(i['title'])}</b>{'' if i['blocks'] else ' <span class=muted>(reported)</span>'}</td>"
        f"<td>{esc(i['text'])}</td></tr>"
        for i in doc["items"]
    )
    win = "".join(
        f"<tr><td>{w['train_from']} to {w['test_from']}</td><td>{w['test_from']} to {w['test_to']}</td>"
        f"<td>{esc(json.dumps(w['params']))}</td><td>{_num(w['train_sharpe'])}</td><td>{_num(w['test_sharpe'])}</td>"
        f"<td>{_pct(w['test_return'])}</td><td>{w['trades']}</td></tr>"
        for w in doc["windows"]
    )
    tiles = [("Out-of-sample return", _pct(o.get("total_return"))), ("OOS Sharpe", _num(o.get("sharpe"))),
             ("OOS trades", str(o.get("trades", 0))), ("Expectancy", f"{_num(o.get('expectancy_r'))} R"),
             ("Kept-back return", _pct(h.get("total_return"))), ("Deflated Sharpe", _num(m.get("dsr"))),
             ("Overfit chance", _pct(m.get("pbo"), 0).lstrip("+")), ("Expected live Sharpe", _num(m["expect"]["sharpe"]))]  # fmt: skip
    parts = [
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Validation: {esc(doc['strategy']['name'])}</title>",
        f"<style>{_CSS}</style></head><body>",
        f"<h1>Report card: {esc(doc['strategy']['name'])}</h1><div class='muted'>{esc(', '.join(doc['symbols']))} · "
        f"{doc['timeframe']} · {doc['start']} to {doc['end']} · kept back from {doc['holdout_from']} · status "
        f"<b>{doc['status']}</b> · fingerprint {doc['fingerprint']}</div>",
        f"<div class='verdict {v['level']}'>{esc(v['text'])}</div>",
        "<div class='grid'>" + "".join(f"<div class='tile'><span class='muted'>{a}</span><b>{b}</b></div>" for a, b in tiles) + "</div>",
        "<h2>Checklist</h2><table>" + rows + "</table>",
        "<h2>Out-of-sample equity (walk-forward test years joined)</h2>", _line_svg(doc["oos_equity"]),
        "<h2>Walk-forward windows</h2><table><tr><th>Chose settings on</th><th>Tested on</th><th>Settings</th>"
        "<th>Train Sharpe</th><th>Test Sharpe</th><th>Test return</th><th>Trades</th></tr>" + win + "</table>",
        f"<h2>Settings chosen</h2><p>{esc(json.dumps(doc['params']))} (best of {doc['configs_tried']} tried)</p>",
        "<h2>Notes</h2><ul>" + "".join(f"<li>{esc(n)}</li>" for n in doc["notes"]) + "</ul></body></html>",
    ]  # fmt: skip
    return "\n".join(parts)


def save(doc: dict[str, Any], folder: Path) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"validation-{doc['strategy']['id']}-{doc['timeframe']}-{doc['fingerprint'][:8]}"
    j, hp = folder / f"{stem}.json", folder / f"{stem}.html"
    doc["report"] = str(hp)
    j.write_text(json.dumps(doc, indent=1, default=_default), encoding="utf-8")
    hp.write_text(to_html(doc), encoding="utf-8")
    return j, hp


def _default(x: Any) -> Any:
    if isinstance(x, (datetime, pd.Timestamp)):
        return x.isoformat()
    if isinstance(x, float) and not math.isfinite(x):
        return None
    if isinstance(x, (np.floating, np.integer)):
        return x.item()
    return str(x)
