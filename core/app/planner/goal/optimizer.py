"""Sizing optimiser (T15): which risk per trade best serves the user's objective, within hard limits.

Grid: 0.10% … 2.00% of equity per trade, step 0.05%. Hard constraints for every objective:

- P(hitting the account loss limit) ≤ 5%;
- risk ≤ ½ Kelly (¼ Kelly when there are fewer than 200 out-of-sample trades);
- risk ≤ the user's cap (never above 2%).

Objectives: ``max_profit`` (highest median ending equity), ``best_balance`` (highest median return ÷ 95th-pct
drawdown; the default), ``hit_target`` (highest chance of the target before the loss limit) and ``safest`` (lowest
chance of losing more than 5% while the median is still positive).

**For a losing system, more risk raises the chance of hitting a target: that is gambling.** No objective sizes up a
strategy whose out-of-sample expectancy (after costs and the haircut) is not positive, and ``hit_target`` also needs
at least 100 out-of-sample trades. The other objectives also need a positive median outcome over the horizon (a
rare-trading strategy can have a positive edge yet lose in most short futures). Ties go to the smaller risk.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from app.planner.goal.models import Objective, UserGoal
from app.planner.goal.montecarlo import F64, GoalSim, RiskStats, TradeSource, simulate_goal

GRID: F64 = np.round(np.arange(0.001, 0.02 + 1e-9, 0.0005), 4)
MAX_P_LOSS_LIMIT = 0.05
MIN_TRADES_HIT_TARGET = 100
SMALL_SAMPLE = 200


@dataclass
class Sizing:
    objective: Objective
    risk: float | None
    stats: RiskStats | None
    reason: str
    kelly: float
    kelly_cap: float
    table: list[RiskStats] = field(default_factory=list)
    allowed: list[float] = field(default_factory=list)
    sim: GoalSim | None = None

    @property
    def refused(self) -> bool:
        return self.risk is None

    def to_dict(self) -> dict[str, object]:
        return {"objective": self.objective.value, "risk": self.risk, "refused": self.refused,
                "reason": self.reason, "kelly": self.kelly, "kelly_cap": self.kelly_cap,
                "allowed": self.allowed, "table": [s.to_dict() for s in self.table]}  # fmt: skip


def kelly_cap(src: TradeSource) -> tuple[float, float]:
    """(fraction of Kelly used, the resulting cap on risk per trade)."""
    frac = 0.25 if src.n < SMALL_SAMPLE else 0.5
    return frac, frac * src.kelly


def optimise(src: TradeSource, goal: UserGoal, *, paths: int | None = None) -> Sizing:
    cap = min(goal.risk_cap, 0.02)
    grid = GRID[cap + 1e-12 >= GRID]
    if grid.size == 0:
        grid = np.array([cap])
    sim = simulate_goal(src, grid, horizon_days=goal.horizon_days, target=goal.target, max_loss=goal.max_loss,
                        paths=paths or goal.n_paths, seed=goal.seed)  # fmt: skip
    table = [sim.at(k) for k in range(grid.size)]
    frac, kcap = kelly_cap(src)
    obj = goal.objective
    base = {"objective": obj, "kelly": src.kelly, "kelly_cap": kcap, "table": table, "sim": sim}

    def refuse(reason: str) -> Sizing:
        return Sizing(risk=None, stats=None, reason=reason, **base)  # type: ignore[arg-type]

    if src.expectancy <= 0:
        return refuse(f"No size makes this goal sensible with this strategy: after costs and the edge-decay haircut "
                      f"it loses on average ({src.expectancy:+.2f} R per trade). More risk would only make the "
                      f"target a bigger gamble.")  # fmt: skip
    if obj is Objective.HIT_TARGET and src.n < MIN_TRADES_HIT_TARGET:
        return refuse(f"No size makes this goal sensible yet: aiming at the target needs a proven edge over at "
                      f"least {MIN_TRADES_HIT_TARGET} out-of-sample trades, and there are {src.n}.")  # fmt: skip
    ok = [k for k, s in enumerate(table) if s.p_loss_limit <= MAX_P_LOSS_LIMIT and grid[k] <= kcap + 1e-12]
    if not ok:
        if kcap < grid[0]:
            return refuse(f"No size fits: even {grid[0]:.2%} per trade is above {'¼' if frac < 0.5 else '½'} of the "
                          f"Kelly bound ({kcap:.2%}) for this strategy.")  # fmt: skip
        return refuse(f"No size fits: every risk from {grid[0]:.2%} has more than a {MAX_P_LOSS_LIMIT:.0%} chance "
                      f"of reaching your {goal.max_loss:.0%} loss limit within the horizon.")  # fmt: skip

    def best_by(score: list[float]) -> int:
        k_best = ok[0]
        for k in ok[1:]:
            if score[k] > score[k_best] + 1e-12:
                k_best = k
        return k_best

    if obj is not Objective.HIT_TARGET:
        pos = [k for k in ok if table[k].median > 0]
        if not pos:
            trades = table[ok[0]].trades
            return refuse(f"No size fits: at every allowed size the typical (median) outcome over "
                          f"{goal.horizon_days} days is a loss. About {trades:.0f} trades in that time are too few "
                          f"for this strategy's rare, large wins to show up. Try a longer horizon.")  # fmt: skip
        ok = pos
    if obj is Objective.MAX_PROFIT:
        k = best_by([s.median for s in table])
        why = "the highest median outcome"
    elif obj is Objective.HIT_TARGET:
        k = best_by([s.p_target for s in table])
        why = "the best chance of reaching the target first"
    elif obj is Objective.SAFEST:
        k = best_by([-s.p_lose_5 for s in table])
        why = "the lowest chance of losing more than 5% while the median is still positive"
    else:
        k = best_by([s.balance for s in table])
        why = "the best median return for its worst-case (95th percentile) drawdown"
    s = table[k]
    reason = (f"{grid[k]:.2%} risk per trade gives {why}, with a {s.p_loss_limit:.0%} chance of reaching your loss "
              f"limit (at most {MAX_P_LOSS_LIMIT:.0%} allowed) and stays within {'¼' if frac < 0.5 else '½'} Kelly "
              f"({kcap:.2%}).")  # fmt: skip
    return Sizing(risk=float(grid[k]), stats=s, reason=reason, allowed=[float(grid[i]) for i in ok], **base)  # type: ignore[arg-type]
