"""Goal simulation (T15): thousands of possible futures for a strategy's trade sequence.

Source of trades: the strategy's **out-of-sample** results in R from the validation lab (T14), never in-sample.
A positive expectancy is cut by the lab's edge-decay haircut (×0.5 for published strategies) by shifting every
trade down, so the shape of wins and losses (streaks, fat tails) is kept.

Each path:

- draws its number of trades over the horizon from a Poisson distribution with the strategy's trades per day;
- resamples trades with the stationary block bootstrap (Politis & Romano 1994, mean block 7 trades), so losing
  streaks stay together;
- risks a fixed fraction of current equity per trade (``compound=True``, how the app sizes) or of the starting
  capital (``compound=False``, the textbook gambler's-ruin case);
- stops at the profit target or the account-level loss limit, whichever comes first.

All risk levels share the same random trades (common random numbers), so comparing sizes is not noise. The
kernel is numba-compiled; 5,000 paths × 200 trades × 39 risk levels take well under a second.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from numpy.typing import NDArray

from app.analysis.indicators._kernels import jit

F64 = NDArray[np.float64]

BLOCK = 7  # mean block length in trades
MAX_TRADES = 5_000  # per path; longer horizons are capped (the panel says so)


@dataclass(frozen=True)
class TradeSource:
    """Out-of-sample trade results (R, after the haircut) and how often the strategy trades."""

    r: F64
    per_day: float
    raw_expectancy: float
    haircut: float = 1.0
    stress_shift: float = 0.0  # extra cost per trade in R when costs double (from the lab's stress run)
    names: tuple[str, ...] = ()
    statuses: tuple[str, ...] = ()
    keys: tuple[str, ...] = ()

    @classmethod
    def from_r(cls, r: Sequence[float] | F64, per_day: float, *, haircut: float = 1.0,
               stress_shift: float = 0.0, name: str = "custom") -> TradeSource:  # fmt: skip
        arr = np.asarray(r, float)
        arr = arr[np.isfinite(arr)]
        if arr.size == 0:
            raise ValueError("no trades")
        mean = float(arr.mean())
        cut = arr - mean * (1 - haircut) if mean > 0 else arr
        return cls(r=cut, per_day=float(per_day), raw_expectancy=mean, haircut=haircut,
                   stress_shift=max(stress_shift, 0.0), names=(name,))  # fmt: skip

    @classmethod
    def from_approvals(cls, approvals: Sequence[Any]) -> TradeSource:
        """Pool the latest validation of one or more strategies (``app.lab.registry.Approval``)."""
        parts, rates, shifts, raw = [], [], [], []
        names, statuses, keys = [], [], []
        haircut = 1.0
        for a in approvals:
            m = a.metrics
            r = np.asarray(m.get("oos_r") or [], float)
            oos = m.get("oos") or {}
            years = float(oos.get("years") or 0)
            trades = int(oos.get("trades") or r.size)
            if r.size == 0 or years <= 0:
                continue
            h = float((m.get("expect") or {}).get("haircut", 1.0))
            src = cls.from_r(r, trades / (years * 365.25), haircut=h)
            stress = (m.get("stress") or {}).get("expectancy_r")
            shift = (
                max(float(oos.get("expectancy_r") or 0) - float(stress), 0.0) if stress is not None else 0.0
            )
            parts.append(src.r)
            rates.append(src.per_day)
            shifts.append(shift)
            raw.append(src.raw_expectancy * r.size)
            haircut = min(haircut, h)
            names.append(a.strategy)
            statuses.append(str(getattr(a.status, "value", a.status)))
            keys.append(a.key)
        if not parts:
            who = ", ".join(getattr(a, "strategy", "?") for a in approvals) or "this strategy"
            raise ValueError(
                f"The validation lab found no out-of-sample trades for {who}: nothing to simulate"
            )
        w = np.asarray(rates)
        r_all = np.concatenate(parts)
        return cls(r=r_all, per_day=float(w.sum()), raw_expectancy=float(sum(raw) / r_all.size), haircut=haircut,
                   stress_shift=float(np.average(shifts, weights=w)) if w.sum() > 0 else 0.0,
                   names=tuple(names), statuses=tuple(statuses), keys=tuple(keys))  # fmt: skip

    @property
    def n(self) -> int:
        return int(self.r.size)

    @property
    def expectancy(self) -> float:
        return float(self.r.mean())

    @property
    def win_rate(self) -> float:
        return float((self.r > 0).mean())

    @property
    def payoff(self) -> float:
        """Average win ÷ average loss (b in Kelly)."""
        w, lo = self.r[self.r > 0], -self.r[self.r < 0]
        return float(w.mean() / lo.mean()) if w.size and lo.size else math.inf if w.size else 0.0

    @property
    def avg_loss(self) -> float:
        lo = -self.r[self.r < 0]
        return float(lo.mean()) if lo.size else 1.0

    @property
    def kelly(self) -> float:
        """f* = p − (1 − p) / b: the fraction of equity to risk per trade that maximises growth (upper bound)."""
        p, b = self.win_rate, self.payoff
        if b <= 0:
            return -1.0
        return p - (1 - p) / b if math.isfinite(b) else p


@dataclass(frozen=True)
class Stress:
    """Overlays: worse win rate, doubled costs, one gap loss."""

    win_rate_drop: float = 0.0  # e.g. 0.05: 5 points of wins become average losses
    cost_shift: float = 0.0  # R subtracted from every trade
    gap: float = 0.0  # one trade per path replaced by this loss in R (e.g. 3)


@dataclass
class GoalSim:
    """Per risk level × path results."""

    risks: F64
    end: F64  # ending equity, × capital; stopped paths keep the equity at the stop
    hit: NDArray[np.int8]  # 1 target, −1 loss limit, 0 neither
    max_dd: F64  # worst peak-to-trough drop of the stopped path (fraction)
    best: F64  # highest equity reached before the loss limit, ignoring the target (any target's odds)
    trades: NDArray[np.int64]  # trades actually taken (stops end a path early)
    planned: NDArray[np.int64]  # trades the horizon would have allowed
    fan: F64 | None = None  # (points, paths) equity at fractions of the horizon, first risk only
    capped: bool = False
    meta: dict[str, Any] = field(default_factory=dict)

    def at(self, k: int) -> RiskStats:
        return RiskStats.of(float(self.risks[k]), self.end[k], self.hit[k], self.max_dd[k], self.trades[k])

    def p_target(self, k: int, target: float) -> float:
        """Chance of reaching ``+target`` before the loss limit, from the same paths."""
        return float((self.best[k] >= 1 + target - 1e-12).mean())


@dataclass(frozen=True)
class RiskStats:
    risk: float
    p_target: float
    p_loss_limit: float
    median: float  # ending return (fraction of capital)
    p10: float
    p90: float
    worst5: float  # 5th percentile ending return
    dd_median: float
    dd_p95: float
    p_lose_5: float  # P(ending loss worse than −5%)
    trades: float

    @classmethod
    def of(
        cls, risk: float, end: F64, hit: NDArray[np.int8], dd: F64, trades: NDArray[np.int64]
    ) -> RiskStats:
        ret = end - 1
        q = np.percentile(ret, [5, 10, 50, 90])
        return cls(risk=risk, p_target=float((hit == 1).mean()), p_loss_limit=float((hit == -1).mean()),
                   median=float(q[2]), p10=float(q[1]), p90=float(q[3]), worst5=float(q[0]),
                   dd_median=float(np.median(dd)), dd_p95=float(np.percentile(dd, 95)),
                   p_lose_5=float((ret < -0.05).mean()), trades=float(trades.mean()))  # fmt: skip

    @property
    def balance(self) -> float:
        """Median return ÷ 95th-percentile drawdown (the best_balance score)."""
        return self.median / max(self.dd_p95, 1e-9)

    def to_dict(self) -> dict[str, float]:
        return {"risk": self.risk, "p_target": self.p_target, "p_loss_limit": self.p_loss_limit,
                "median": self.median, "p10": self.p10, "p90": self.p90, "worst5": self.worst5,
                "dd_median": self.dd_median, "dd_p95": self.dd_p95, "p_lose_5": self.p_lose_5,
                "trades": self.trades}  # fmt: skip


@jit
def _kernel(r: F64, counts: NDArray[np.int64], risks: F64, up: float, down: float, block_p: float, seed: int,
            flip_p: float, flip_to: float, shift: float, gap: float, compound: bool, n_fan: int,
            end: F64, hit: NDArray[np.int8], max_dd: F64, best: F64, taken: NDArray[np.int64],
            fan: F64) -> None:  # fmt: skip
    np.random.seed(seed)
    n_r = r.size
    n_k = risks.size
    n_p = counts.size
    e = np.empty(n_k)  # stopped path (target or loss limit)
    peak = np.empty(n_k)
    dd = np.empty(n_k)
    st = np.empty(n_k, np.int8)
    u = np.empty(n_k)  # loss limit only: for the odds of any other target
    ubest = np.empty(n_k)
    ualive = np.empty(n_k, np.bool_)
    steps = np.empty(n_k, np.int64)
    for p in range(n_p):
        n = counts[p]
        for k in range(n_k):
            e[k] = 1.0
            peak[k] = 1.0
            dd[k] = 0.0
            st[k] = 0
            u[k] = 1.0
            ubest[k] = 1.0
            ualive[k] = True
            steps[k] = 0
        gap_at = np.random.randint(0, n) if gap > 0 and n > 0 else -1
        idx = 0
        j = 0
        if n_fan > 0:
            fan[0, p] = 1.0
            j = 1
        for t in range(n):
            idx = np.random.randint(0, n_r) if t == 0 or np.random.random() < block_p else (idx + 1) % n_r
            x = r[idx]
            if flip_p > 0 and x > 0 and np.random.random() < flip_p:
                x = -flip_to
            x -= shift
            if t == gap_at:
                x = -gap
            any_alive = False
            for k in range(n_k):
                f = risks[k]
                if st[k] == 0:
                    e[k] = e[k] * (1 + f * x) if compound else e[k] + f * x
                    if e[k] < 0:
                        e[k] = 0.0
                    steps[k] += 1
                    if e[k] > peak[k]:
                        peak[k] = e[k]
                    d = 1 - e[k] / peak[k]
                    if d > dd[k]:
                        dd[k] = d
                    if e[k] >= up:
                        st[k] = 1
                    elif e[k] <= down:
                        st[k] = -1
                if ualive[k]:
                    u[k] = u[k] * (1 + f * x) if compound else u[k] + f * x
                    if u[k] > ubest[k]:
                        ubest[k] = u[k]
                    if u[k] <= down:
                        ualive[k] = False
                if st[k] == 0 or ualive[k]:
                    any_alive = True
            if n_fan > 0:
                while j < n_fan and (j * n) // (n_fan - 1) <= t + 1:
                    fan[j, p] = e[0]
                    j += 1
            if not any_alive and n_fan == 0:
                break
        if n_fan > 0:
            while j < n_fan:
                fan[j, p] = e[0]
                j += 1
        for k in range(n_k):
            end[k, p] = e[k]
            hit[k, p] = st[k]
            max_dd[k, p] = dd[k]
            best[k, p] = ubest[k]
            taken[k, p] = steps[k]


def simulate_goal(src: TradeSource, risks: Sequence[float] | F64, *, horizon_days: float, target: float,
                  max_loss: float, paths: int = 5_000, seed: int = 0, stress: Stress | None = None,
                  compound: bool = True, block: float = BLOCK, fan_points: int = 0,
                  trades: int | None = None) -> GoalSim:  # fmt: skip
    """Simulate every risk level on the same random trades. ``trades`` fixes the count per path (tests)."""
    rk = np.asarray(risks, float)
    rng = np.random.default_rng(seed)
    if trades is not None:
        counts = np.full(paths, trades, np.int64)
    else:
        counts = rng.poisson(max(src.per_day * horizon_days, 0.0), paths).astype(np.int64)
    capped = bool((counts > MAX_TRADES).any())
    counts = np.minimum(counts, MAX_TRADES)
    s = stress or Stress()
    wr = src.win_rate
    flip_p = min(s.win_rate_drop / wr, 1.0) if s.win_rate_drop > 0 and wr > 0 else 0.0
    shape = (rk.size, paths)
    end, dd, best = np.empty(shape), np.empty(shape), np.empty(shape)
    hit = np.empty(shape, np.int8)
    taken = np.empty(shape, np.int64)
    fan = np.empty((max(fan_points, 1), paths))
    up = 1 + target if math.isfinite(target) else math.inf
    _kernel(src.r, counts, rk, up, 1 - max_loss, 1.0 / max(block, 1.0), int(rng.integers(0, 2**31 - 1)),
            flip_p, src.avg_loss, s.cost_shift, s.gap, compound, fan_points, end, hit, dd, best, taken, fan)  # fmt: skip
    return GoalSim(risks=rk, end=end, hit=hit, max_dd=dd, best=best, trades=taken, planned=counts,
                   fan=fan if fan_points > 0 else None, capped=capped)  # fmt: skip


def fan_chart(sim: GoalSim, capital: float, horizon_days: float) -> dict[str, Any]:
    """Percentiles 5/25/50/75/95 of equity at even steps of the horizon (first risk level)."""
    if sim.fan is None:
        return {}
    q = np.percentile(sim.fan, [5, 25, 50, 75, 95], axis=1) * capital
    days = np.linspace(0, horizon_days, sim.fan.shape[0])
    return {"days": [round(float(d), 2) for d in days],
            **{f"p{p}": [round(float(v), 2) for v in row] for p, row in zip((5, 25, 50, 75, 95), q, strict=True)}}  # fmt: skip


def histogram(end: F64, capital: float, bins: int = 30) -> dict[str, list[float]]:
    counts, edges = np.histogram(end * capital, bins=bins)
    return {"edges": [round(float(x), 2) for x in edges], "counts": [int(c) for c in counts]}
