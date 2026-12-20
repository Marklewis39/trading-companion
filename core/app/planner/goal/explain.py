"""The goal planner's answer in plain language (T15). Every number comes with one sentence saying what it means."""

from __future__ import annotations

import time
from typing import Any

from app.planner.goal.feasibility import _days, feasibility, ruin_demo, sanity_check
from app.planner.goal.models import UserGoal
from app.planner.goal.montecarlo import RiskStats, Stress, TradeSource, fan_chart, histogram, simulate_goal
from app.planner.goal.optimizer import GRID, optimise

DISCLAIMER = "Simulations are estimates based on past behaviour, not guarantees."
HORIZON_STEPS = (2, 3, 6)


def _money(x: float, cur: str) -> str:
    return f"{x:,.2f} {cur}".strip()


def numbers(s: RiskStats, goal: UserGoal, cur: str) -> list[dict[str, Any]]:
    """The headline numbers, each with its one-sentence explanation."""
    cap = float(goal.capital)
    return [
        {"key": "p_target", "label": "Chance of reaching the target", "value": s.p_target, "format": "pct",
         "text": f"In {s.p_target:.0%} of the simulated futures the account reached +{goal.target:.0%} "
                 f"({_money(cap * (1 + goal.target), cur)}) before the loss limit and within {_days(goal.horizon_days)}."},
        {"key": "p_loss_limit", "label": "Chance of hitting the loss limit", "value": s.p_loss_limit, "format": "pct",
         "text": f"In {s.p_loss_limit:.0%} of them the account fell to −{goal.max_loss:.0%} "
                 f"({_money(cap * (1 - goal.max_loss), cur)}) first, and trading would stop."},
        {"key": "median", "label": "Typical outcome", "value": s.median, "format": "ret",
         "text": f"Half the futures ended above {s.median:+.1%} ({_money(cap * (1 + s.median), cur)}) and half below."},
        {"key": "range", "label": "Likely range", "value": [s.p10, s.p90], "format": "ret_range",
         "text": f"Eight in ten futures ended between {s.p10:+.1%} and {s.p90:+.1%}."},
        {"key": "worst5", "label": "Bad case (worst 5%)", "value": s.worst5, "format": "ret",
         "text": f"One future in twenty ended at {s.worst5:+.1%} ({_money(cap * (1 + s.worst5), cur)}) or worse."},
        {"key": "dd_median", "label": "Typical drawdown", "value": s.dd_median, "format": "pct",
         "text": f"On the way, the account typically dropped {s.dd_median:.1%} from a high before recovering or stopping."},
        {"key": "dd_p95", "label": "Bad-case drawdown", "value": s.dd_p95, "format": "pct",
         "text": f"In one future in twenty the drop from a high reached {s.dd_p95:.1%} or more."},
        {"key": "trades", "label": "Expected trades", "value": s.trades, "format": "num",
         "text": f"About {s.trades:.0f} trades on average before the horizon ended or a limit stopped trading."},
        {"key": "risk", "label": "Risk per trade", "value": s.risk, "format": "pct2",
         "text": f"Each trade risks {s.risk:.2%} of the account at the time ({_money(cap * s.risk, cur)} now) "
                 f"if its stop is hit."},
    ]  # fmt: skip


def suggestions(src: TradeSource, goal: UserGoal, risk: float, s: RiskStats, sim_best: Any,
                chosen: float | None) -> list[dict[str, Any]]:  # fmt: skip
    out: list[dict[str, Any]] = []
    if s.p_target < 0.5:
        for pct in range(int(goal.target * 100) - 1, 0, -1):
            t = pct / 100
            p = sim_best(t)
            if p >= 0.5:
                out.append({"kind": "target", "target": t, "p_target": p,
                            "text": f"Lower the target to +{pct}% ({p:.0%} chance)"})  # fmt: skip
                break
        for m in HORIZON_STEPS:
            h = goal.horizon_days * m
            if h > 3650:
                break
            sim = simulate_goal(src, [risk], horizon_days=h, target=goal.target, max_loss=goal.max_loss,
                                paths=min(goal.n_paths, 3_000), seed=goal.seed + m)  # fmt: skip
            p = float((sim.hit[0] == 1).mean())
            if p >= 0.5:
                out.append({"kind": "horizon", "horizon_days": h, "p_target": p,
                            "text": f"Extend the horizon to {_days(h)} ({p:.0%} chance)"})  # fmt: skip
                break
    if chosen is not None and (goal.current_risk is None or abs(goal.current_risk - chosen) > 1e-9):
        out.append({"kind": "risk", "risk": chosen, "text": f"Use {chosen:.2%} risk per trade"})
    return out


def plan_goal(goal: UserGoal, src: TradeSource, *, currency: str = "") -> dict[str, Any]:
    """Run the whole goal planner: sizing, outcomes, stress, feasibility, suggestions, sanity card, ruin demo."""
    t0 = time.perf_counter()
    cap = float(goal.capital)
    sizing = optimise(src, goal)
    cap_risk = min(goal.risk_cap, 0.02)
    risk = sizing.risk if sizing.risk is not None else min(goal.current_risk or 0.005, cap_risk)
    main = simulate_goal(src, [risk], horizon_days=goal.horizon_days, target=goal.target, max_loss=goal.max_loss,
                         paths=goal.n_paths, seed=goal.seed, fan_points=21)  # fmt: skip
    s = main.at(0)
    stresses = []
    for key, label, st in (
        ("win_rate", "Win rate 5 points lower", Stress(win_rate_drop=0.05)),
        ("costs", "Costs doubled", Stress(cost_shift=max(src.stress_shift, 0.05 * src.avg_loss))),
        ("gap", "One 3R gap loss", Stress(gap=3.0)),
    ):
        x = simulate_goal(src, [risk], horizon_days=goal.horizon_days, target=goal.target, max_loss=goal.max_loss,
                          paths=goal.n_paths, seed=goal.seed, stress=st).at(0)  # fmt: skip
        stresses.append({"key": key, "label": label, **x.to_dict(),
                         "text": f"{label}: {x.p_target:.0%} chance of the target, {x.p_loss_limit:.0%} of the loss "
                                 f"limit, median {x.median:+.1%}."})  # fmt: skip
    feas = feasibility(src, goal.target, goal.horizon_days, risk, paths=goal.n_paths, seed=goal.seed)
    warnings = []
    not_ok = [f"{n} ({st})" for n, st in zip(src.names, src.statuses, strict=False) if st != "approved"]
    if not_ok:
        warnings.append(f"Not approved by the validation lab: {', '.join(not_ok)}. These numbers describe past "
                        f"out-of-sample trades that did not pass every check.")  # fmt: skip
    if src.haircut < 1:
        warnings.append(f"Expected results use {src.haircut:.0%} of the past edge: published strategies lose about "
                        f"half their edge once widely known.")  # fmt: skip
    if src.n < 200:
        warnings.append(
            f"Only {src.n} out-of-sample trades: the ranges are wide and sizing is capped at ¼ Kelly."
        )
    if main.capped:
        warnings.append(
            "Some futures had more trades than the simulation allows (5,000); they were cut there."
        )
    if sizing.refused:
        warnings.append(f"The numbers below use {risk:.2%} per trade for reference only.")
    result = {
        "goal": goal.model_dump(mode="json"),
        "source": {"strategies": list(src.names), "statuses": list(src.statuses), "approvals": list(src.keys),
                   "trades": src.n, "per_day": src.per_day, "expectancy_r": src.expectancy,
                   "raw_expectancy_r": src.raw_expectancy, "haircut": src.haircut, "win_rate": src.win_rate,
                   "payoff": src.payoff, "kelly": src.kelly},
        "sizing": sizing.to_dict(),
        "risk": risk,
        "result": s.to_dict(),
        "numbers": numbers(s, goal, currency),
        "feasibility": feas.to_dict(),
        "stress": stresses,
        "fan": fan_chart(main, cap, goal.horizon_days),
        "histogram": histogram(main.end[0], cap),
        "suggestions": suggestions(src, goal, risk, s, lambda t: main.p_target(0, t), sizing.risk),
        "sanity": sanity_check(src, cap, goal.target, goal.horizon_days, currency, seed=goal.seed),
        "ruin": ruin_demo(src, cap, seed=goal.seed),
        "kelly_text": (f"Kelly upper bound {src.kelly:.1%} per trade (win rate {src.win_rate:.0%}, average win "
                       f"{src.payoff:.2f}× the average loss); the planner uses at most {sizing.kelly_cap:.2%}."
                       if src.kelly > 0 else "Kelly says risk nothing: this strategy has no edge after costs."),
        "warnings": warnings,
        "disclaimer": DISCLAIMER,
        "grid": [float(GRID[0]), float(min(GRID[-1], cap_risk))],
        "currency": currency,
    }  # fmt: skip
    result["elapsed_ms"] = round((time.perf_counter() - t0) * 1000)
    return result
