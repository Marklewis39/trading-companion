"""T15: Monte Carlo goal planner — closed-form checks, the gambling rule, sizing objectives, explanations, speed."""

from __future__ import annotations

import math
import time
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import numpy as np
import pytest

from app.lab.registry import Approval, ApprovalStatus
from app.planner.goal import (
    GRID,
    Objective,
    Stress,
    TradeSource,
    UserGoal,
    feasibility,
    optimise,
    plan_goal,
    ruin_demo,
    sanity_check,
    simulate_goal,
)
from app.planner.goal.explain import suggestions


def lattice_ruin(f: float, up: float = 0.2, down: float = 0.1, p: float = 0.4, b: int = 2) -> float:
    """Exact P(+up before −down) for fixed-money bets of f: +b·f with probability p, −f otherwise."""
    u, d = round(up / f), round(down / f)
    n = u + d
    a, rhs = np.eye(n + 1), np.zeros(n + 1)
    for i in range(n + 1):
        x = i - d
        if x >= u:
            rhs[i] = 1
        elif x > -d:
            a[i, min(x + b, u) + d] -= p
            a[i, x - 1 + d] -= 1 - p
    return float(np.linalg.solve(a, rhs)[d])


def coin(p: float = 0.4, b: float = 2.0) -> TradeSource:
    """i.i.d. fixed-R trades with win rate p exactly (resampled one at a time)."""
    k = 1000
    w = round(p * k)
    return TradeSource.from_r([b] * w + [-1.0] * (k - w), per_day=1.0)


@pytest.mark.parametrize(("f", "spec"), [(0.005, 0.98), (0.01, 0.85), (0.02, 0.65)])
def test_closed_form_gamblers_ruin(f: float, spec: float) -> None:
    """Win rate 40%, 2:1, +20% / −10%: the simulation matches the exact answer (and the spec) within 2 points."""
    exact = lattice_ruin(f)
    assert abs(exact - spec) <= 0.02
    sim = simulate_goal(coin(), [f], horizon_days=0, target=0.2, max_loss=0.1, paths=20_000, compound=False,
                        block=1, trades=5_000, seed=1)  # fmt: skip
    assert abs(float((sim.hit[0] == 1).mean()) - exact) <= 0.02
    assert abs(sim.p_target(0, 0.2) - exact) <= 0.02  # the same answer from the "best before ruin" record


def test_compounding_matches_an_independent_simulation() -> None:
    rng = np.random.default_rng(5)
    f, n = 0.02, 20_000
    eq, state = np.ones(n), np.zeros(n)
    for _ in range(3000):
        live = state == 0
        if not live.any():
            break
        eq = np.where(live, eq * np.where(rng.random(n) < 0.4, 1 + 2 * f, 1 - f), eq)
        state = np.where(live & (eq >= 1.2), 1, np.where(live & (eq <= 0.9), -1, state))
    ref = float((state == 1).mean())
    sim = simulate_goal(coin(), [f], horizon_days=0, target=0.2, max_loss=0.1, paths=n, block=1, trades=3000)
    assert abs(float((sim.hit[0] == 1).mean()) - ref) <= 0.02


def test_block_bootstrap_keeps_losing_streaks() -> None:
    r = np.r_[np.full(20, -1.0), np.full(20, 1.5)].repeat(1)
    src = TradeSource.from_r(np.tile(r, 10), per_day=1.0)
    iid = simulate_goal(src, [0.01], horizon_days=0, target=math.inf, max_loss=0.999, paths=4000, block=1,
                        trades=200)  # fmt: skip
    blk = simulate_goal(src, [0.01], horizon_days=0, target=math.inf, max_loss=0.999, paths=4000, block=10,
                        trades=200)  # fmt: skip
    assert np.median(blk.max_dd[0]) > 1.5 * np.median(iid.max_dd[0])


def test_poisson_trade_count_and_stops() -> None:
    src = coin(0.55, 1.5)
    sim = simulate_goal(src, [0.01], horizon_days=100, target=10.0, max_loss=0.99, paths=5000)
    assert abs(sim.planned.mean() - 100) < 1.5 and abs(sim.planned.var() - 100) < 10
    stopped = simulate_goal(src, [0.02], horizon_days=1000, target=0.1, max_loss=0.1, paths=2000)
    s = stopped.at(0)
    assert s.p_target + s.p_loss_limit > 0.99 and s.trades < 1000
    assert np.all(stopped.end[0][stopped.hit[0] == 1] >= 1.1) and np.all(
        stopped.end[0][stopped.hit[0] == -1] <= 0.9
    )


def test_haircut_and_stress_overlays() -> None:
    src = TradeSource.from_r([2.0, -1.0, -1.0, 2.0, -1.0], per_day=1.0, haircut=0.5)
    assert src.raw_expectancy == pytest.approx(0.2) and src.expectancy == pytest.approx(0.1)
    assert TradeSource.from_r([1.0, -2.0], per_day=1, haircut=0.5).expectancy == pytest.approx(
        -0.5
    )  # no lift
    base = coin(0.5, 2.0)
    kw: dict[str, Any] = {
        "horizon_days": 0,
        "target": math.inf,
        "max_loss": 0.999,
        "paths": 4000,
        "trades": 200,
    }
    plain = simulate_goal(base, [0.01], **kw).at(0)
    for st in (Stress(win_rate_drop=0.05), Stress(cost_shift=0.1), Stress(gap=3.0)):
        worse = simulate_goal(base, [0.01], stress=st, **kw).at(0)
        assert worse.median < plain.median
    gap = simulate_goal(base, [0.01], stress=Stress(gap=3.0), **kw)
    assert (
        0.95 < (1 + gap.at(0).median) / (1 + plain.median) < 0.99
    )  # one 3% loss instead of an average trade


def test_hit_target_never_sizes_up_a_losing_strategy() -> None:
    """For a losing system more risk raises the chance of hitting a target (gambling): the planner refuses."""
    losing = coin(0.30, 2.0)  # −0.1 R per trade
    goal = UserGoal(capital=Decimal(1000), target=0.2, horizon_days=365, max_loss=0.5, strategies=["x"],
                    objective=Objective.HIT_TARGET)  # fmt: skip
    s = optimise(losing, goal, paths=2000)
    assert s.refused and s.risk is None and "No size makes this goal sensible" in s.reason
    p = [t.p_target for t in s.table]
    assert p[-1] > p[0]  # the trap the rule protects against: bigger bets "help"
    for obj in Objective:
        assert optimise(losing, goal.model_copy(update={"objective": obj}), paths=1000).refused
    few = TradeSource.from_r(coin(0.5, 2.0).r[:80], per_day=1.0)
    assert "100 out-of-sample trades" in optimise(few, goal, paths=1000).reason


def test_objectives_and_hard_limits() -> None:
    src = coin(0.45, 2.0)  # +0.35 R, Kelly 17.5%
    goal = UserGoal(capital=Decimal(1000), target=0.3, horizon_days=365, max_loss=0.15, strategies=["x"])
    res = {o: optimise(src, goal.model_copy(update={"objective": o}), paths=2000) for o in Objective}
    for s in res.values():
        assert not s.refused and s.stats is not None
        assert s.stats.p_loss_limit <= 0.05 and s.risk is not None and s.risk <= min(0.02, 0.5 * src.kelly)
    assert res[Objective.SAFEST].risk == GRID[0]
    assert res[Objective.MAX_PROFIT].risk >= res[Objective.BEST_BALANCE].risk  # type: ignore[operator]
    hit = res[Objective.HIT_TARGET]
    assert hit.stats is not None and all(hit.stats.p_target >= t.p_target - 1e-9 for t in hit.table
                                         if t.risk in hit.allowed)  # fmt: skip
    capped = optimise(src, goal.model_copy(update={"risk_cap": 0.005}), paths=1000)
    assert capped.risk is not None and capped.risk <= 0.005
    small = TradeSource.from_r(src.r[:150], per_day=1.0)  # < 200 trades: quarter Kelly
    assert optimise(small, goal, paths=1000).kelly_cap == pytest.approx(0.25 * small.kelly)
    rare = TradeSource.from_r(
        coin(0.2, 5.0).r, per_day=0.05
    )  # +0.2 R but 5 trades in 100 days: most futures lose
    short = goal.model_copy(update={"horizon_days": 100})
    assert optimise(rare, short, paths=1000).reason.startswith(
        "No size fits: at every allowed size the typical"
    )
    assert not optimise(
        rare, short.model_copy(update={"objective": Objective.HIT_TARGET}), paths=1000
    ).refused
    tight = optimise(src, goal.model_copy(update={"max_loss": 0.01}), paths=1000)
    assert tight.refused and "loss limit" in tight.reason


def test_feasibility_sanity_card_and_ruin_demo() -> None:
    src = coin(0.45, 2.0)
    assert feasibility(src, 0.02, 365, 0.005).label == "Realistic"
    assert feasibility(src, 50.0, 30, 0.005).label == "Unrealistic"
    labels = [feasibility(src, t, 180, 0.01).label for t in (0.05, 0.3, 0.45, 2.0)]
    assert labels == sorted(labels, key=["Realistic", "Ambitious", "Aggressive", "Unrealistic"].index)
    assert sanity_check(src, 1000, 0.1, 365) is None
    card = sanity_check(coin(0.45, 2.0), 100, 1.5, 20, "USD")  # $5-10 a day on $100
    assert card is not None and card["risk_needed"] >= 0.05
    assert "chance of losing half the account from a high within 200 trades" in card["text"]
    assert "USD" in card["text"]
    # the knowledge-base example: 10% risk, 45% wins, 2R → over 90% chance of a 50% drawdown within 200 trades
    half = simulate_goal(
        src, [0.10], horizon_days=0, target=math.inf, max_loss=0.999, paths=10_000, trades=200
    )
    assert float((half.max_dd[0] >= 0.5).mean()) >= 0.9
    demo = ruin_demo(src, 1000, paths=1000)
    assert [d["risk"] for d in demo] == [0.01, 0.02, 0.05, 0.10]
    assert demo[0]["p_lose_half"] < demo[-1]["p_lose_half"] and len(demo[0]["fan"]["p50"]) == 21


def test_plan_goal_explains_every_number() -> None:
    goal = UserGoal(capital=Decimal(1000), target=0.25, horizon_days=90, max_loss=0.1, strategies=["s1_turtle"],
                    current_risk=0.005)  # fmt: skip
    out = plan_goal(goal, coin(0.45, 2.0), currency="USD")
    assert out["disclaimer"] == "Simulations are estimates based on past behaviour, not guarantees."
    assert len(out["numbers"]) >= 8
    for n in out["numbers"]:
        assert n["text"].endswith(".") and len(n["text"]) > 30 and n["text"].count(". ") == 0  # one sentence
    assert {s["key"] for s in out["stress"]} == {"win_rate", "costs", "gap"}
    assert out["feasibility"]["label"] in ("Realistic", "Ambitious", "Aggressive", "Unrealistic")
    fan = out["fan"]
    assert len(fan["days"]) == 21 and fan["p5"][0] == fan["p95"][0] == 1000
    assert all(a <= b for a, b in zip(fan["p5"], fan["p95"], strict=True))
    assert sum(out["histogram"]["counts"]) == goal.n_paths
    kinds = {s["kind"] for s in out["suggestions"]}
    assert "risk" in kinds
    if out["result"]["p_target"] < 0.5:
        assert "target" in kinds
    hard = plan_goal(goal.model_copy(update={"target": 1.0}), coin(0.45, 2.0))
    assert any(s["text"].startswith("Lower the target to +") for s in hard["suggestions"])
    short = goal.model_copy(update={"target": 0.2, "horizon_days": 30})
    st = simulate_goal(coin(0.45, 2.0), [0.01], horizon_days=30, target=0.2, max_loss=0.1, paths=2000).at(0)
    sug = suggestions(coin(0.45, 2.0), short, 0.01, st, lambda t: 0.0, None)
    assert st.p_target < 0.5 and any(s["text"].startswith("Extend the horizon to") for s in sug)


def test_source_from_validation_records() -> None:
    def appr(sid: str, status: ApprovalStatus, r: list[float], trades: int, years: float) -> Approval:
        m = {"oos_r": r, "oos": {"trades": trades, "years": years, "expectancy_r": float(np.mean(r))},
             "stress": {"expectancy_r": float(np.mean(r)) - 0.08}, "expect": {"haircut": 0.5}}  # fmt: skip
        now = datetime(2026, 12, 1, tzinfo=UTC)
        return Approval(strategy=sid, version="1", symbols=["XAUUSD"], timeframe="D1", cost_profile="x",
                        status=status, params={}, metrics=m, validated_at=now, expires=now)  # fmt: skip

    a = appr("s1_turtle", ApprovalStatus.EXPERIMENTAL, [2.0, -1.0, -1.0, 3.0], 40, 4.0)
    b = appr("s3_ma_pullback", ApprovalStatus.APPROVED, [1.0, -1.0, 1.0], 73, 2.0)
    src = TradeSource.from_approvals([a, b])
    assert src.n == 7 and src.per_day == pytest.approx(40 / (4 * 365.25) + 73 / (2 * 365.25))
    assert src.haircut == 0.5 and src.stress_shift == pytest.approx(0.08)
    assert src.names == ("s1_turtle", "s3_ma_pullback") and src.statuses == ("experimental", "approved")
    out = plan_goal(UserGoal(capital=Decimal(500), target=0.1, horizon_days=365, max_loss=0.1,
                             strategies=["s1_turtle", "s3_ma_pullback"], paths=1000), src)  # fmt: skip
    assert any("Not approved by the validation lab: s1_turtle (experimental)" in w for w in out["warnings"])
    assert any("¼ Kelly" in w for w in out["warnings"])
    with pytest.raises(ValueError, match="validation lab"):
        TradeSource.from_approvals([appr("x", ApprovalStatus.PAPER, [], 0, 0.0)])


def test_runs_in_under_a_second() -> None:
    src = coin(0.45, 2.0)
    simulate_goal(src, [0.01], horizon_days=0, target=0.2, max_loss=0.1, paths=100, trades=10)  # compile
    t = time.perf_counter()
    simulate_goal(src, [0.01], horizon_days=0, target=0.2, max_loss=0.1, paths=5000, trades=200)
    one = time.perf_counter() - t
    t = time.perf_counter()
    simulate_goal(src, GRID, horizon_days=0, target=0.2, max_loss=0.1, paths=5000, trades=200)
    grid = time.perf_counter() - t
    assert one < 1.0 and grid < 1.0, (one, grid)
