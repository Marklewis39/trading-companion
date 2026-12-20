"""How realistic a goal is (T15): feasibility rating, daily/monthly sanity check and the ruin demo."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from app.planner.goal.montecarlo import TradeSource, fan_chart, simulate_goal

SANITY_DAY = 0.01  # targets above ~1% a day or ~10% a month get the sanity card
SANITY_MONTH = 0.10
SANITY_GRID = np.round(np.arange(0.005, 0.25 + 1e-9, 0.005), 4)
RUIN_RISKS = (0.01, 0.02, 0.05, 0.10)
RUIN_TRADES = 200


@dataclass(frozen=True)
class Feasibility:
    label: str  # Realistic | Ambitious | Aggressive | Unrealistic
    percentile: float  # where the target sits in the strategy's own outcomes over the horizon
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {"label": self.label, "percentile": self.percentile, "text": self.text}


def feasibility(src: TradeSource, target: float, horizon_days: float, risk: float, *, paths: int = 5_000,
                seed: int = 0) -> Feasibility:  # fmt: skip
    """Compare the required return with the strategy's outcome distribution over the same horizon (no limits):
    above the median Ambitious, above the 90th percentile Aggressive, above the 99th Unrealistic."""
    sim = simulate_goal(src, [risk], horizon_days=horizon_days, target=math.inf, max_loss=1.0, paths=paths,
                        seed=seed + 7)  # fmt: skip
    ret = sim.end[0] - 1
    pct = float((ret < target).mean())
    q50, q90, q99 = (float(x) for x in np.percentile(ret, [50, 90, 99]))
    if target <= q50:
        label, why = "Realistic", "at or below its typical (median) result"
    elif target <= q90:
        label, why = "Ambitious", "better than its typical result but inside its best 10%"
    elif target <= q99:
        label, why = "Aggressive", "only reached in its best 10% of outcomes"
    else:
        label, why = "Unrealistic", "beyond even its best 1% of outcomes"
    text = (f"{label}: +{target:.0%} in {_days(horizon_days)} is {why} at {risk:.2%} risk per trade "
            f"(median {q50:+.1%}, best 10% above {q90:+.1%}).")  # fmt: skip
    return Feasibility(label, pct, text)


def sanity_check(src: TradeSource, capital: float, target: float, horizon_days: float, currency: str = "",
                 *, paths: int = 3_000, seed: int = 0) -> dict[str, Any] | None:  # fmt: skip
    """Targets above ~1%/day or ~10%/month: the risk they would need, next to the chance of losing half."""
    daily = (1 + target) ** (1 / horizon_days) - 1
    monthly = (1 + target) ** (30 / horizon_days) - 1
    if daily <= SANITY_DAY and monthly <= SANITY_MONTH:
        return None
    sim = simulate_goal(src, SANITY_GRID, horizon_days=horizon_days, target=target, max_loss=0.999, paths=paths,
                        seed=seed + 11)  # fmt: skip
    p = (sim.hit == 1).mean(axis=1)
    k = int(np.argmax(p >= 0.5)) if (p >= 0.5).any() else int(np.argmax(p))
    need = float(SANITY_GRID[k])
    half = simulate_goal(src, [need], horizon_days=horizon_days, target=math.inf, max_loss=0.999, paths=paths,
                         seed=seed + 13, trades=RUIN_TRADES)  # fmt: skip
    p_half = float((half.max_dd[0] >= 0.5).mean())  # half the account lost from a high (a 50% drawdown)
    money = capital * target
    cur = f" {currency}" if currency else ""
    per_day = money / horizon_days
    reach = (
        f"about {need:.0%} risk per trade"
        if p[k] >= 0.5
        else f"more than {SANITY_GRID[-1]:.0%} risk per trade"
    )
    text = (f"To make {money:,.2f}{cur} in {_days(horizon_days)} (about {per_day:,.2f}{cur} a day) on "
            f"{capital:,.2f}{cur} you'd need {reach}. With this strategy ({src.win_rate:.0%} wins, average win "
            f"{src.payoff:.1f}× the average loss) that gives a {p_half:.0%} chance of losing half the account "
            f"from a high within {RUIN_TRADES} trades.")  # fmt: skip
    return {"daily": daily, "monthly": monthly, "risk_needed": need, "p_target_at_need": float(p[k]),
            "p_lose_half": p_half, "text": text}  # fmt: skip


def ruin_demo(src: TradeSource, capital: float, *, paths: int = 2_000, seed: int = 0) -> list[dict[str, Any]]:
    """The same strategy at 1%, 2%, 5% and 10% risk over 200 trades, side by side (educational)."""
    out = []
    for r in RUIN_RISKS:
        sim = simulate_goal(src, [r], horizon_days=RUIN_TRADES, target=math.inf, max_loss=0.999, paths=paths,
                            seed=seed + 17, trades=RUIN_TRADES, fan_points=21)  # fmt: skip
        fan = fan_chart(sim, capital, RUIN_TRADES)
        fan["trades"] = fan.pop("days")
        p_half = float((sim.max_dd[0] >= 0.5).mean())
        med = float(np.median(sim.end[0]) - 1)
        out.append({"risk": r, "p_lose_half": p_half, "median": med, "fan": fan,
                    "text": f"At {r:.0%} risk: median {med:+.0%} after {RUIN_TRADES} trades, "
                            f"{p_half:.0%} chance of a 50% drawdown on the way."})  # fmt: skip
    return out


def _days(d: float) -> str:
    if d >= 60 and d % 30 < 3:
        return f"{round(d / 30)} months"
    if d >= 14 and d % 7 == 0:
        return f"{int(d // 7)} weeks"
    return f"{d:g} day{'s' if d != 1 else ''}"
