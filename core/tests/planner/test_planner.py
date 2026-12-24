from __future__ import annotations

import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd
import pytest

from app.connectors.paper import PaperBroker, PaperConfig
from app.domain import AccountState, Direction, Quote, Side, SwapMode, Timeframe, TradePlanRequest
from app.news import EconomicEvent, Impact, Tier
from app.planner import (
    BarReturns,
    PlanContext,
    PlanJournal,
    Planner,
    PlannerOptions,
    StrategyHint,
    TradeSpec,
    Verdict,
    confirmation_text,
    send,
    simulate,
    stale_reason,
    timeframe_for,
)
from app.planner.montecarlo import Carry, historical_base_rate, wilson
from app.risk import RiskLedger, RiskManager
from tests.data.helpers import make_bars
from tests.factories import btc_perp, btcusdt, eurusd, flat_bar, xauusd

NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)  # Tuesday


def bars_for(
    spec_price: float,
    vol: float,
    *,
    days: int = 120,
    tf: Timeframe = Timeframe.M15,
    seed: int = 3,
    fx: bool = True,
) -> pd.DataFrame:
    return make_bars(NOW - timedelta(days=days), NOW, tf, fx_hours=fx, price=spec_price, vol=vol, seed=seed)


def quote_at(symbol: str, bars: pd.DataFrame, spread: str, tick: str) -> Quote:
    last = Decimal(str(bars["close"].iloc[-1])).quantize(Decimal(tick))
    return Quote(symbol=symbol, ts=NOW, bid=last, ask=last + Decimal(spread))


def account(equity: str = "10000", currency: str = "USD") -> AccountState:
    return AccountState(
        account_id="a", currency=currency, balance=Decimal(equity), equity=Decimal(equity), as_of=NOW
    )


def planner(**kw: Any) -> Planner:
    return Planner(RiskManager(RiskLedger()), PlannerOptions(seed=7, **kw))


def gold_ctx(**kw: Any) -> PlanContext:
    bars = kw.pop("bars", None)
    if bars is None:
        bars = bars_for(2400, 0.0012)
    spec = xauusd()
    return PlanContext(spec=spec, quote=quote_at(spec.symbol, bars, "0.20", "0.01"), account=kw.pop("account", account()),
                       bars=bars, now=kw.pop("now", NOW), **kw)  # fmt: skip


def gold_req(**kw: Any) -> TradePlanRequest:
    base: dict[str, Any] = {"symbol": "XAUUSD.m", "capital": Decimal(10000), "target_profit": Decimal(100),
                            "time_limit": timedelta(hours=8), "direction": Direction.BUY}  # fmt: skip
    return TradePlanRequest(**(base | kw))


# ---------------------------------------------------------------- the simulation engine


@pytest.mark.parametrize(
    ("s", "t"),
    [(0.01, 0.01), (0.01, 0.02), (0.02, 0.01), (0.01, 0.03), (0.03, 0.01), (0.015, 0.015), (0.005, 0.015),
     (0.015, 0.005), (0.02, 0.03), (0.012, 0.02)],
)  # fmt: skip
def test_gamblers_ruin(s: float, t: float) -> None:
    """Acceptance: zero-drift random walk, no costs → P(target first) = s/(s+t) within ±1.5 points."""
    hist = BarReturns.random_walk(50_000, 0.001, np.random.default_rng(1))
    trade = TradeSpec(
        direction=1,
        entry_bid=100.0,
        spread=0.0,
        stop=100 * np.exp(-s),
        target=100 * np.exp(t),
        money_per_price_unit=1.0,
    )
    r = simulate(trade, hist, 2_500, n_paths=6_000, block=1, seed=2)
    assert r.p_timeout < 0.02
    assert abs(r.p_target / (r.p_target + r.p_stop) - s / (s + t)) <= 0.015  # among paths that finished


def test_costs_lower_odds_and_ev_by_the_expected_amount() -> None:
    hist = BarReturns.random_walk(20_000, 0.001, np.random.default_rng(4))
    free = TradeSpec(1, 100.0, 0.0, 99.0, 101.5, 10.0)
    a = simulate(free, hist, 1_000, n_paths=5_000, block=1, seed=5)
    b = simulate(
        TradeSpec(1, 100.0, 0.0, 99.0, 101.5, 10.0, fixed_costs=3.0),
        hist,
        1_000,
        n_paths=5_000,
        block=1,
        seed=5,
    )
    assert b.ev == pytest.approx(a.ev - 3.0) and b.p_target == a.p_target
    # a SELL exits at the ask: the spread makes its stop nearer and its target further
    short = simulate(
        TradeSpec(-1, 100.0, 0.0, 101.0, 98.5, 10.0), hist, 1_000, n_paths=5_000, block=1, seed=5
    )
    wide = simulate(
        TradeSpec(-1, 100.0, 0.05, 101.0, 98.5, 10.0), hist, 1_000, n_paths=5_000, block=1, seed=5
    )
    assert wide.p_target < short.p_target and wide.ev < short.ev


def test_stop_counts_first_when_one_bar_touches_both() -> None:
    hist = BarReturns(o=np.zeros(3), h=np.full(3, 0.05), lo=np.full(3, -0.05), c=np.zeros(3))
    r = simulate(TradeSpec(1, 100.0, 0.0, 99.0, 101.0, 1.0), hist, 5, n_paths=100, block=1, seed=1)
    assert r.p_stop == 1.0


def test_gap_through_stop_fills_at_the_open() -> None:
    # bar 0: gaps down 5% at the open; bar 1: gaps up 5%. Mean move is zero, so de-meaning changes nothing.
    hist = BarReturns(
        o=np.array([-0.05, 0.05]),
        h=np.array([-0.05, 0.06]),
        lo=np.array([-0.06, 0.05]),
        c=np.array([-0.05, 0.05]),
    )
    r = simulate(TradeSpec(1, 100.0, 0.0, 99.0, 110.0, 1.0), hist, 3, n_paths=200, block=1, seed=1)
    stopped = r.pnl[r.outcome == -1]
    assert len(stopped) and stopped.min() < -4.5  # filled near 95, not at the 99 stop


def test_carry_charged_only_while_open() -> None:
    hist = BarReturns.random_walk(5_000, 0.001, np.random.default_rng(3))
    base = simulate(TradeSpec(1, 100.0, 0.0, 99.5, 100.5, 10.0), hist, 400, n_paths=3_000, block=1, seed=9)
    fund = simulate(
        TradeSpec(1, 100.0, 0.0, 99.5, 100.5, 10.0),
        hist,
        400,
        n_paths=3_000,
        block=1,
        seed=9,
        carries=(Carry(20, 2.0),),
    )
    still_open = np.mean(base.exit_step > 20)
    assert base.ev - fund.ev == pytest.approx(2.0 * still_open)


def test_overnight_fees_are_charged_once_however_they_are_stated(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[float, float]] = []

    def spy(trade: TradeSpec, *a: Any, **kw: Any) -> Any:
        seen.append((trade.fixed_costs, sum(c.cost for c in kw["carries"])))
        return simulate(trade, *a, **kw)

    monkeypatch.setattr("app.planner.planner.simulate", spy)
    ctx = gold_ctx()
    for spec in (
        xauusd(swap_mode=SwapMode.NONE),
        xauusd(swap_long=Decimal(-45)),
        xauusd(swap_mode=SwapMode.POINTS, swap_long=Decimal(-45)),  # 45 points = 45 dollars a lot
    ):
        planner().plan(gold_req(time_limit=timedelta(hours=24)), replace(ctx, spec=spec))
    free, money, points = seen[0], seen[len(seen) // 3], seen[2 * len(seen) // 3]
    assert free[1] == 0 and money[1] > 0 and money == points
    assert money[0] == pytest.approx(free[0], rel=0.2)  # the fee is not also part of the fixed costs


def test_speed_ten_thousand_paths_five_hundred_steps() -> None:
    """Acceptance: 10,000 x 500 steps in < 1.5 s."""
    hist = BarReturns.random_walk(20_000, 0.002, np.random.default_rng(1))
    simulate(TradeSpec(1, 100.0, 0.01, 98.0, 103.0, 1.0), hist, 50, n_paths=100, seed=1)  # warm-up
    best = float("inf")
    for _ in range(3):  # best of 3: a busy machine must not fail the test
        t0 = time.perf_counter()
        simulate(TradeSpec(1, 100.0, 0.01, 98.0, 103.0, 1.0), hist, 500, n_paths=10_000, seed=1)
        best = min(best, time.perf_counter() - t0)
    assert best < 1.5


def test_wilson_and_base_rate() -> None:
    lo, hi = wilson(50, 100)
    assert lo == pytest.approx(0.404, abs=0.002) and hi == pytest.approx(0.596, abs=0.002)
    rng = np.random.default_rng(2)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, 20_000)))
    br = historical_base_rate(c, c * 1.0005, c * 0.9995, np.full(c.shape, 0.2), 1, 1.0, 1.0, 400)
    assert br.n > 1000 and abs(br.p - 0.5) < 0.06


# ---------------------------------------------------------------- the plan


def test_timeframe_choice() -> None:
    assert timeframe_for(timedelta(hours=2)) is Timeframe.M5
    assert timeframe_for(timedelta(hours=20)) is Timeframe.M15
    assert timeframe_for(timedelta(days=3)) is Timeframe.H1
    assert timeframe_for(timedelta(days=10)) is Timeframe.H4


def test_gold_plan_sizes_within_risk_and_pays_the_profit_asked() -> None:
    plan = planner().plan(gold_req(), gold_ctx())
    assert plan.side is Side.BUY and plan.lots > 0 and plan.sim is not None
    assert plan.risk_money <= Decimal(50)  # 0.5% of 10,000
    net = plan.reward_money - plan.costs
    one_tick = Decimal("0.01") * 100 * plan.lots  # tick x contract x lots
    assert Decimal(100) <= net <= Decimal(100) + one_tick
    assert plan.intent is not None and plan.intent.lots == plan.lots and plan.intent.stop_loss == plan.stop
    assert plan.verdict is Verdict.CAUTION  # no validated strategy → never Go


def test_explanations_for_every_number() -> None:
    plan = planner().plan(gold_req(), gold_ctx())
    for key in ("capital", "risk_money", "reward_money", "costs", "lots", "stop", "target", "margin", "realism",
                "p_target", "breakeven", "ev", "range", "base_rate"):  # fmt: skip
        assert plan.explain.get(key)
    assert "NOT the amount at risk" in plan.explain["capital"]


def test_minimum_lot_is_blocked_not_rounded_up() -> None:
    """Acceptance: the minimum-lot case is Blocked with the small-account explanation."""
    plan = planner().plan(
        gold_req(capital=Decimal(200), target_profit=Decimal(20)), gold_ctx(account=account("200"))
    )
    assert plan.verdict is Verdict.BLOCKED and plan.lots == 0 and plan.intent is None
    assert any("smallest size" in r and "cent/micro" in r for r in plan.reasons)


def test_news_inside_window_warns_and_widens_the_distribution() -> None:
    """Acceptance: a Tier-1 event in the window adds the news warning and widens the P&L range."""
    cpi = EconomicEvent(source="t", value_id="1", event_id="cpi", time_utc=NOW + timedelta(hours=3, minutes=30),
                        country="US", currency="USD", title="CPI m/m", impact=Impact.HIGH, tier=Tier.ONE)  # fmt: skip
    p = planner(optimise=False)
    quiet = p.plan(gold_req(), gold_ctx())
    news = p.plan(gold_req(), gold_ctx(events=[cpi]))
    assert news.verdict is Verdict.WARN and any("news" in r for r in news.reasons)
    assert any("US CPI" in w for w in news.warnings)
    assert quiet.sim is not None and news.sim is not None
    assert news.sim.p_timeout < quiet.sim.p_timeout  # the jump resolves more trades early


def test_never_go_without_a_validated_strategy() -> None:
    p = planner(optimise=False)
    for seed in (1, 2, 3, 4):
        ctx = gold_ctx(
            bars=bars_for(2400, 0.0012, seed=seed), strategy=StrategyHint("s1", Side.BUY, validated=False)
        )
        for profit in (Decimal(60), Decimal(100), Decimal(200)):
            plan = p.plan(gold_req(target_profit=profit, direction=Direction.AUTO), ctx)
            assert plan.verdict is not Verdict.GO


def test_auto_direction_without_edge_offers_both_sides() -> None:
    plan = planner().plan(gold_req(direction=Direction.AUTO), gold_ctx())
    assert plan.side is None and "coin flip" in plan.reasons[0]
    assert {s.direction for s in plan.suggestions} == {Direction.BUY, Direction.SELL}


def test_unrealistic_target_warns_and_suggests_alternatives() -> None:
    plan = planner().plan(gold_req(target_profit=Decimal(900), time_limit=timedelta(hours=1)), gold_ctx())
    assert plan.verdict in (Verdict.WARN, Verdict.BLOCKED)
    assert plan.realism > 3 or plan.verdict is Verdict.BLOCKED
    assert plan.suggestions and all(s.p_target >= 0.35 for s in plan.suggestions)


def test_small_target_is_blocked_by_reward_to_risk() -> None:
    plan = planner().plan(gold_req(target_profit=Decimal(10)), gold_ctx())
    assert plan.verdict is Verdict.BLOCKED and any("Target is only" in r for r in plan.reasons)


def test_weekend_crossing_plan_uses_the_gap_model() -> None:
    fri = datetime(2026, 12, 11, 18, 0, tzinfo=UTC)
    bars = make_bars(
        fri - timedelta(days=200), fri, Timeframe.H1, fx_hours=True, price=2400, vol=0.0003, seed=5
    )
    spec = xauusd()
    ctx = PlanContext(
        spec=spec, quote=quote_at(spec.symbol, bars, "0.20", "0.01"), account=account(), bars=bars, now=fri
    )
    plan = planner(optimise=False).plan(
        gold_req(time_limit=timedelta(days=3), target_profit=Decimal(150)), ctx
    )
    assert any("weekend" in w for w in plan.warnings)


def test_perpetual_crossing_funding_pays_it() -> None:
    bars = bars_for(60000, 0.002, fx=False, seed=8)
    spec = btc_perp()
    ctx_args: dict[str, Any] = dict(
        spec=spec,
        quote=quote_at(spec.symbol, bars, "0.1", "0.1"),
        account=account("10000", "USDT"),
        bars=bars,
        now=NOW,
    )
    req = TradePlanRequest(symbol=spec.symbol, capital=Decimal(10000), target_profit=Decimal(100),
                           time_limit=timedelta(hours=20), direction=Direction.BUY)  # fmt: skip
    p = planner(optimise=False)
    free = p.plan(req, PlanContext(**ctx_args))
    paid = p.plan(req, PlanContext(**ctx_args, funding_rate=Decimal("0.001")))
    assert free.sim is not None and paid.sim is not None and paid.sim.ev < free.sim.ev


def test_spot_crypto_cannot_sell() -> None:
    bars = bars_for(60000, 0.002, fx=False, seed=8)
    spec = btcusdt()
    ctx = PlanContext(
        spec=spec,
        quote=quote_at(spec.symbol, bars, "0.01", "0.01"),
        account=account("10000", "USDT"),
        bars=bars,
        now=NOW,
    )
    plan = planner().plan(TradePlanRequest(symbol=spec.symbol, capital=Decimal(10000), target_profit=Decimal(50),
                                           time_limit=timedelta(hours=8), direction=Direction.SELL), ctx)  # fmt: skip
    assert plan.verdict is Verdict.BLOCKED and any("spot" in r for r in plan.reasons)


def test_same_seed_same_plan() -> None:
    a = planner(optimise=False).plan(gold_req(), gold_ctx())
    b = planner(optimise=False).plan(gold_req(), gold_ctx())
    assert a.sim == b.sim and a.lots == b.lots and a.target == b.target


# ---------------------------------------------------------------- decision step


def test_plans_go_stale() -> None:
    plan = planner(optimise=False).plan(gold_req(), gold_ctx())
    q = Quote(symbol=plan.symbol, ts=NOW, bid=plan.entry - Decimal("0.20"), ask=plan.entry)
    assert stale_reason(plan, q, NOW + timedelta(seconds=30)) is None
    assert "2 minutes" in (stale_reason(plan, q, NOW + timedelta(minutes=3)) or "")
    moved = Quote(
        symbol=plan.symbol,
        ts=NOW,
        bid=plan.entry + plan.stop_distance,
        ask=plan.entry + plan.stop_distance + Decimal("0.2"),
    )
    assert "moved" in (stale_reason(plan, moved, NOW) or "")
    text = confirmation_text(plan, "USD")
    assert f"lose about {plan.risk_money:.2f} USD" in text and "odds" in text


async def test_plan_to_paper_trade_to_journal() -> None:
    """Acceptance: plan → paper trade → outcome shows in the journal next to the predicted odds."""
    spec = eurusd()
    bars = bars_for(1.08, 0.0003, seed=11)
    broker = PaperBroker([spec], PaperConfig())
    last = Decimal(str(bars["close"].iloc[-1])).quantize(Decimal("0.00001"))
    broker.feed_bar("EURUSD", flat_bar(NOW, str(last)))
    await broker.connect()
    q = await broker.quote("EURUSD")
    ctx = PlanContext(spec=spec, quote=q, account=await broker.account(), bars=bars, now=NOW)
    plan = planner(optimise=False).plan(
        TradePlanRequest(symbol="EURUSD", capital=Decimal(10000), target_profit=Decimal(80), time_limit=timedelta(hours=8),
                         direction=Direction.BUY), ctx)  # fmt: skip
    assert plan.intent is not None, plan.reasons
    journal = PlanJournal()
    journal.record_plan(plan)
    ack = await send(plan, broker, q, NOW + timedelta(seconds=20))
    assert ack.ok and ack.position_id
    journal.record_order(plan.id, ack.position_id, "paper")
    broker.feed_bar("EURUSD", flat_bar(NOW + timedelta(minutes=30), str(plan.target + Decimal("0.0005"))))
    assert await broker.positions() == []
    assert await journal.sync_outcomes(broker, NOW - timedelta(days=1), NOW + timedelta(days=1)) == 1
    (row,) = journal.rows()
    assert row.status == "paper" and row.result == "target" and row.pnl is not None and row.pnl > 0
    assert row.p_target == plan.sim.p_target if plan.sim else False


async def test_blocked_plans_cannot_be_sent() -> None:
    plan = planner().plan(gold_req(target_profit=Decimal(10)), gold_ctx())
    with pytest.raises(ValueError, match="not approved"):
        await send(plan, object(), gold_ctx().quote, NOW)
