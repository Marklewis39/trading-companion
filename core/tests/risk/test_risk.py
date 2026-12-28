from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.connectors.errors import ConnectionLost
from app.connectors.paper import PaperBroker, PaperConfig
from app.domain import (
    AccountState,
    AssetClass,
    OrderIntent,
    OrderType,
    Position,
    Quote,
    RiskSettings,
    Side,
    StaticFxConverter,
    SwapMode,
    SymbolSpec,
    beginner_settings,
    max_open_trades_text,
)
from app.risk import (
    Correlations,
    MarketContext,
    RejectCode,
    RiskLedger,
    RiskManager,
    TradeRequest,
    breakeven_win_rate,
    combined_risk,
    kill_switch,
    realised_r,
    stop_change_error,
    trading_day,
    weekend_flatten_due,
)
from app.risk.correlation import Exposure
from app.risk.costs import round_trip_costs
from tests.factories import btc_perp, btcusdt, eurusd, flat_bar, usdjpy, xauusd

TUE = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)  # Tuesday


def acct(equity: str = "10000", **kw: Any) -> AccountState:
    return AccountState(account_id="t", currency=kw.pop("currency", "USD"), balance=Decimal(kw.pop("balance", equity)),
                        equity=Decimal(equity), as_of=TUE, **kw)  # fmt: skip


def quote(symbol: str, bid: str, ask: str) -> Quote:
    return Quote(symbol=symbol, ts=TUE, bid=Decimal(bid), ask=Decimal(ask))


def ctx(
    spec: SymbolSpec, bid: str, ask: str, *, equity: str = "10000", now: datetime = TUE, **kw: Any
) -> MarketContext:
    a = kw.pop("account", None) or acct(equity)
    return MarketContext(account=a, spec=spec, quote=quote(spec.symbol, bid, ask), now=now, **kw)


def req(symbol: str, side: Side, stop: str | None, target: str | None = None, **kw: Any) -> TradeRequest:
    return TradeRequest(symbol=symbol, side=side, stop=None if stop is None else Decimal(stop),
                        target=None if target is None else Decimal(target), **kw)  # fmt: skip


def manager(settings: RiskSettings | None = None, path: Path | str = ":memory:", **kw: Any) -> RiskManager:
    ledger = RiskLedger(path)
    if settings is not None:
        ledger.state.settings = settings
    return RiskManager(ledger, **kw)


def codes(d: Any) -> set[RejectCode]:
    return {r.code for r in d.reasons}


def pos(symbol: str, side: Side, lots: str, open_price: str, stop: str | None, pid: str = "p1") -> Position:
    return Position(id=pid, symbol=symbol, side=side, lots=Decimal(lots), open_price=Decimal(open_price),
                    open_time=TUE, stop_loss=None if stop is None else Decimal(stop))  # fmt: skip


# ---------------------------------------------------------------- sizing


def test_gold_worked_example() -> None:
    """Acceptance: XAUUSD, $10k equity, 0.5% risk, $8 stop → 0.06 lots (0.0625 rounded DOWN)."""
    d = manager().evaluate(
        req("XAUUSD.m", Side.BUY, "2392.00", "2412.00"), ctx(xauusd(), "2399.80", "2400.00")
    )
    assert d.approved, d.summary
    assert d.lots == Decimal("0.06") and d.risk_money == Decimal("48.00")
    assert (
        d.intent is not None and d.intent.stop_loss == Decimal("2392.00") and d.intent.lots == Decimal("0.06")
    )


def test_usdjpy_converts_yen_tick_value() -> None:
    fx = StaticFxConverter({("USD", "JPY"): Decimal("150")})
    d = manager(fx=fx).evaluate(
        req("USDJPY", Side.BUY, "149.500", "151.000"), ctx(usdjpy(), "149.990", "150.000")
    )
    # 0.5 yen stop x 100,000 = 50,000 JPY per lot = 333.33 USD → 50 / 333.33 = 0.15 lots
    assert d.approved and d.lots == Decimal("0.15")


def test_eurgbp_uses_gbp_tick_value() -> None:
    spec = eurusd(symbol="EURGBP", quote="GBP", tick_value_ccy="GBP")
    fx = StaticFxConverter({("GBP", "USD"): Decimal("1.25")})
    d = manager(fx=fx).evaluate(
        req("EURGBP", Side.SELL, "0.85300", "0.84500"), ctx(spec, "0.85000", "0.85010")
    )
    # 30 pips x £10 x 1.25 = $375 per lot → 50/375 = 0.133 → 0.13
    assert d.approved and d.lots == Decimal("0.13")


def test_index_cfd_and_crypto_contract() -> None:
    us500 = SymbolSpec(symbol="US500", asset_class=AssetClass.INDEX, base="US500", quote="USD", tick_value_ccy="USD",
                       digits=2, tick_size=Decimal("0.01"), tick_value=Decimal("0.01"), contract_size=Decimal("1"),
                       lot_min=Decimal("0.1"), lot_max=Decimal("100"), lot_step=Decimal("0.1"), margin_rate=Decimal("0.05"))  # fmt: skip
    d = manager().evaluate(req("US500", Side.BUY, "5970.00", "6060.00"), ctx(us500, "5999.50", "6000.00"))
    assert d.approved and d.lots == Decimal("1.6")  # $30 per lot → 50/30 = 1.66 → 1.6
    m = manager()
    m.ledger.state.settings = RiskSettings(max_margin_share=Decimal(1), min_margin_level_pct=Decimal(100))
    d = m.evaluate(
        req("BTC/USDT", Side.BUY, "58800", "62400"),
        ctx(btcusdt(), "59999", "60000", account=acct("10000", currency="USDT")),
    )
    assert d.approved and d.lots == Decimal("0.04166")  # 50 / 1200 = 0.041666 → down to the 0.00001 step


def test_never_rounds_up_to_the_minimum_lot() -> None:
    d = manager().evaluate(
        req("XAUUSD.m", Side.BUY, "2300.00", "2600.00"), ctx(xauusd(), "2399.80", "2400.00", equity="500")
    )
    assert not d.approved and RejectCode.BELOW_MIN_LOT in codes(d)
    assert d.lots == 0 and any("cent or micro" in a for a in d.alternatives)
    # nearest rounding would give 0.07 (0.0675) and exceed the budget; must be 0.06
    d = manager().evaluate(
        req("XAUUSD.m", Side.BUY, "2392.60", "2420.00"), ctx(xauusd(), "2399.80", "2400.00")
    )
    assert d.lots == Decimal("0.06") and d.risk_money <= Decimal(50)


def test_users_own_size_is_checked() -> None:
    d = manager().evaluate(
        req("XAUUSD.m", Side.BUY, "2392.00", "2412.00", lots=Decimal("0.5")),
        ctx(xauusd(), "2399.80", "2400.00"),
    )
    assert not d.approved and RejectCode.SIZE_OVER_RISK in codes(d) and "0.06" in d.reasons[0].text


def test_reports_every_failing_check() -> None:
    m = manager()
    m.ledger.roll(TUE, Decimal(10000))
    m.ledger.state.trades_today = 6
    d = m.evaluate(req("EURUSD", Side.BUY, "1.07990", "1.08010"), ctx(eurusd(), "1.08000", "1.08004"))
    assert {RejectCode.MAX_TRADES, RejectCode.STOP_TOO_TIGHT, RejectCode.SPREAD_VS_STOP} <= codes(d)
    assert d.summary.startswith("Skipped: ") and d.summary.count(";") >= 2


def test_stop_rules() -> None:
    m = manager()
    assert RejectCode.NO_STOP in codes(
        m.evaluate(req("EURUSD", Side.BUY, None), ctx(eurusd(), "1.08000", "1.08010"))
    )
    assert RejectCode.BAD_STOPS in codes(
        m.evaluate(req("EURUSD", Side.BUY, "1.09000"), ctx(eurusd(), "1.08000", "1.08010"))
    )
    wide = m.evaluate(req("EURUSD", Side.BUY, "1.02000", "1.20000"), ctx(eurusd(), "1.08000", "1.08010"))
    assert RejectCode.STOP_TOO_WIDE in codes(wide)
    atr = Decimal("0.00400")
    noise = m.evaluate(
        req("EURUSD", Side.BUY, "1.07900", "1.08300", atr=atr), ctx(eurusd(), "1.08000", "1.08010")
    )
    assert RejectCode.STOP_TOO_TIGHT in codes(noise)
    far = m.evaluate(
        req("EURUSD", Side.BUY, "1.05000", "1.13000", atr=atr), ctx(eurusd(), "1.08000", "1.08010")
    )
    assert RejectCode.STOP_TOO_WIDE in codes(far)
    ok = m.evaluate(
        req("EURUSD", Side.BUY, "1.05000", "1.13000", atr=atr, wide_stop_ok=True),
        ctx(eurusd(), "1.08000", "1.08010"),
    )
    assert RejectCode.STOP_TOO_WIDE not in codes(ok)


def test_reward_risk_costs_and_breakeven() -> None:
    m = manager()
    low_rr = m.evaluate(req("EURUSD", Side.BUY, "1.07800", "1.08200"), ctx(eurusd(), "1.08000", "1.08010"))
    assert RejectCode.REWARD_RISK in codes(low_rr)
    costly = manager(RiskSettings(max_spread_to_stop=Decimal("0.5"), min_stop_spreads=Decimal(1)))
    d = costly.evaluate(req("EURUSD", Side.BUY, "1.07950", "1.08100"), ctx(eurusd(), "1.08000", "1.08020"))
    assert RejectCode.COSTS in codes(d)
    good = m.evaluate(req("EURUSD", Side.BUY, "1.07800", "1.08400"), ctx(eurusd(), "1.08000", "1.08010"))
    assert (
        good.approved
        and good.breakeven_win_rate is not None
        and Decimal("0.35") < good.breakeven_win_rate < Decimal("0.38")
    )  # 1/(1+1.86) plus costs
    assert breakeven_win_rate(Decimal(100), Decimal(200), Decimal(0)) == 1 / Decimal(3)


@pytest.mark.parametrize(
    ("spec", "want"),
    [
        (eurusd(), "7.5"),  # stated in money
        (eurusd(swap_mode=SwapMode.POINTS), "7.5"),  # the same fee stated in points
        (eurusd(swap_mode=SwapMode.NONE), "0"),
        (eurusd(swap_ccy="EUR"), "8.25"),  # charged in euros, account in dollars
    ],
)
def test_overnight_fees_count_however_the_broker_states_them(spec: SymbolSpec, want: str) -> None:
    fx = StaticFxConverter({("EUR", "USD"): Decimal("1.1")})
    costs = round_trip_costs(spec, Side.BUY, Decimal(1), Decimal("1.08"), Decimal("0.0001"), "USD", fx=fx,
                             hold=timedelta(days=1), now=datetime(2026, 1, 12, 12, tzinfo=UTC))  # fmt: skip
    assert costs.swap == Decimal(want)  # Monday to Tuesday: one night


def test_spread_backstop() -> None:
    d = manager().evaluate(
        req("EURUSD", Side.BUY, "1.07500", "1.09000"),
        ctx(eurusd(), "1.08000", "1.08040", spread_median=Decimal("0.00010")),
    )
    assert RejectCode.SPREAD_WIDE in codes(d)


# ---------------------------------------------------------------- portfolio


def test_portfolio_heat() -> None:
    m = manager()
    open_pos = [
        pos("XAUUSD.m", Side.BUY, "0.06", "2400.00", "2392.00", f"p{i}") for i in range(5)
    ]  # 48 each = 2.4%
    c = ctx(eurusd(), "1.08000", "1.08010", positions=[*open_pos[:4], pos("USDJPY", Side.BUY, "0.15", "150", None, "p9")],
            specs={"XAUUSD.m": xauusd(), "USDJPY": usdjpy()})  # fmt: skip
    m.ledger.state.settings = RiskSettings(max_open_positions=10)
    d = m.evaluate(req("EURUSD", Side.BUY, "1.07800", "1.08400"), c)
    assert RejectCode.HEAT in codes(d)  # 4 x 48 + no-stop 200 + 50 > 300
    breakeven = [pos("XAUUSD.m", Side.BUY, "0.06", "2400.00", "2401.00", f"p{i}") for i in range(4)]
    d = m.evaluate(
        req("EURUSD", Side.BUY, "1.07800", "1.08400"),
        ctx(eurusd(), "1.08000", "1.08010", positions=breakeven, specs={"XAUUSD.m": xauusd()}),
    )
    assert d.approved  # stops at breakeven carry no risk


def test_correlated_heat_and_hedges() -> None:
    m = manager()
    gbp = eurusd(symbol="GBPUSD", base="GBP")
    long_gbp = [pos("GBPUSD", Side.BUY, "0.6", "1.27000", "1.26800")]  # $120 risk
    c = ctx(eurusd(), "1.08000", "1.08010", positions=long_gbp, specs={"GBPUSD": gbp})
    d = m.evaluate(req("EURUSD", Side.BUY, "1.07800", "1.08400"), c)
    assert (
        RejectCode.CORRELATED_HEAT in codes(d) and "GBPUSD" in d.summary
    )  # √(120²+48²+2·0.8·120·48) ≈ 161 > 150 (1.5%)
    short = m.evaluate(req("EURUSD", Side.SELL, "1.08200", "1.07600"), c)
    assert RejectCode.CORRELATED_HEAT not in codes(short)
    corr = Correlations()
    assert combined_risk(
        [Exposure("EURUSD", Decimal(50), 1), Exposure("GBPUSD", Decimal(50), 1)], corr
    ) > Decimal(94)


def test_measured_correlations_override_defaults() -> None:
    corr = Correlations()
    base = [1.0 + 0.01 * ((i * 7) % 5) for i in range(70)]
    a = [100 * x for x in base]
    b = [50 * (2 - x) for x in base]  # moves against a
    corr.update({"AAA": a, "BBB": b})
    assert corr.rho("AAA", "BBB") < -0.9 and corr.rho("EURUSD", "GBPUSD") == 0.8


def test_no_averaging_down() -> None:
    losing = [pos("EURUSD", Side.BUY, "0.1", "1.08500", "1.08000")]
    d = manager().evaluate(
        req("EURUSD", Side.BUY, "1.07800", "1.08400"), ctx(eurusd(), "1.08000", "1.08010", positions=losing)
    )
    assert RejectCode.AVERAGING_DOWN in codes(d)


def test_margin_limits() -> None:
    a = acct("1000", margin_used=Decimal("200"))
    d = manager().evaluate(
        req("XAUUSD.m", Side.BUY, "2398.00", "2404.00"), ctx(xauusd(), "2399.80", "2400.00", account=a)
    )
    # 2.5 x 0.01 per $2 stop... size 0.02 lots → margin 0.02*100*2400*0.05 = 240 > 30% of 800
    assert RejectCode.MARGIN in codes(d)


def test_perpetual_liquidation_and_spot_short() -> None:
    m = manager(RiskSettings(max_margin_share=Decimal(1), min_margin_level_pct=Decimal(100)))
    a = acct("10000", currency="USDT")
    d = m.evaluate(
        req("BTC/USDT:USDT", Side.BUY, "54000", "69000", leverage=Decimal(20)),
        ctx(btc_perp(), "59999.9", "60000.0", account=a),
    )
    assert RejectCode.LIQUIDATION in codes(d)
    ok = m.evaluate(
        req("BTC/USDT:USDT", Side.BUY, "58800", "62400", leverage=Decimal(5)),
        ctx(btc_perp(), "59999.9", "60000.0", account=a),
    )
    assert ok.approved, ok.summary
    short = m.evaluate(
        req("BTC/USDT", Side.SELL, "61200", "58200"), ctx(btcusdt(), "59999", "60000", account=a)
    )
    assert RejectCode.NO_SHORT in codes(short)


# ---------------------------------------------------------------- account limits and streaks


def test_daily_loss_lock_survives_restart(tmp_path: Path) -> None:
    """Acceptance: restart mid-day keeps the daily loss lock."""
    p = tmp_path / "risk.sqlite"
    m = manager(path=p)
    m.ledger.roll(TUE - timedelta(hours=2), Decimal(10000))
    d = m.evaluate(
        req("XAUUSD.m", Side.BUY, "2392.00", "2412.00"), ctx(xauusd(), "2399.80", "2400.00", equity="9690")
    )
    assert RejectCode.DAILY_LOSS in codes(d)
    restarted = manager(path=p)
    d = restarted.evaluate(
        req("XAUUSD.m", Side.BUY, "2392.00", "2412.00"), ctx(xauusd(), "2399.80", "2400.00", equity="9690")
    )
    assert RejectCode.DAILY_LOSS in codes(d)
    next_day = TUE + timedelta(days=1)
    d = restarted.evaluate(
        req("XAUUSD.m", Side.BUY, "2392.00", "2412.00"),
        ctx(xauusd(), "2399.80", "2400.00", equity="9690", now=next_day),
    )
    assert RejectCode.DAILY_LOSS not in codes(d)


def test_trading_day_rolls_at_new_york_close() -> None:
    assert trading_day(datetime(2026, 12, 8, 21, 59, tzinfo=UTC)).day == 8  # 16:59 NY
    assert trading_day(datetime(2026, 12, 8, 22, 0, tzinfo=UTC)).day == 9  # 17:00 NY: next day


def test_drawdown_halt_needs_review() -> None:
    m = manager()
    m.ledger.roll(TUE - timedelta(days=3), Decimal(12000))
    d = m.evaluate(
        req("XAUUSD.m", Side.BUY, "2392.00", "2412.00"), ctx(xauusd(), "2399.80", "2400.00", equity="10000")
    )
    assert RejectCode.HALTED in codes(d) and m.ledger.state.halted
    m.ledger.resume_after_review(Decimal(10000))
    assert m.evaluate(
        req("XAUUSD.m", Side.BUY, "2392.00", "2412.00"), ctx(xauusd(), "2399.80", "2400.00")
    ).approved


def test_losses_cooldown_and_step_down() -> None:
    m = manager()
    m.ledger.roll(TUE, Decimal(10000))
    m.record_closed(Decimal(-50), TUE - timedelta(minutes=30))
    m.record_closed(Decimal(-50), TUE - timedelta(minutes=10))
    d = m.evaluate(req("XAUUSD.m", Side.BUY, "2392.00", "2412.00"), ctx(xauusd(), "2399.80", "2400.00"))
    assert RejectCode.COOLDOWN in codes(d) and "50 min" in d.summary
    later = TUE + timedelta(hours=1)
    d = m.evaluate(
        req("XAUUSD.m", Side.BUY, "2392.00", "2412.00"), ctx(xauusd(), "2399.80", "2400.00", now=later)
    )
    assert d.approved and d.lots == Decimal("0.03") and any("halved" in w for w in d.warnings)
    m.record_closed(Decimal(-50), later)
    d = m.evaluate(
        req("XAUUSD.m", Side.BUY, "2392.00", "2412.00"),
        ctx(xauusd(), "2399.80", "2400.00", now=later + timedelta(hours=2)),
    )
    assert RejectCode.MAX_LOSSES in codes(d)
    m.record_closed(Decimal(80), later)
    assert m.ledger.state.consecutive_losses == 0


def test_stop_discipline_event() -> None:
    m = manager()
    assert (
        m.record_closed(Decimal(-60), TUE, realised_r(Decimal(100), Decimal("98.8"), Decimal(99), 1)) is True
    )
    assert m.ledger.state.stop_discipline_events == 1


def test_risk_increases_wait_24_hours(tmp_path: Path) -> None:
    led = RiskLedger(tmp_path / "r.sqlite")
    delayed = led.change_settings(RiskSettings(risk_per_trade=Decimal("0.01"), max_trades_per_day=3), TUE)
    assert led.settings.max_trades_per_day == 3  # stricter: now
    assert led.settings.risk_per_trade == Decimal("0.005") and "risk_per_trade" in delayed
    led2 = RiskLedger(tmp_path / "r.sqlite")
    led2.roll(TUE + timedelta(hours=23), Decimal(10000))
    assert led2.settings.risk_per_trade == Decimal("0.005")
    led2.roll(TUE + timedelta(hours=24), Decimal(10000))
    assert led2.settings.risk_per_trade == Decimal("0.01")


def test_a_raised_limit_stays_unconfirmed_until_the_user_confirms(tmp_path: Path) -> None:
    led = RiskLedger(tmp_path / "r.sqlite")
    led.change_settings(RiskSettings(risk_per_trade=Decimal("0.01")), TUE)
    assert not led.raise_unconfirmed(TUE + timedelta(hours=23))
    assert led.raise_unconfirmed(TUE + timedelta(hours=24))  # due counts, applied or not
    led.apply_due(TUE + timedelta(hours=24))
    other = RiskLedger(tmp_path / "r.sqlite", "alpaca")  # shared by every platform, survives a restart
    assert other.settings.risk_per_trade == Decimal("0.01") and other.raise_unconfirmed(TUE)
    other.confirm_raise()
    assert not RiskLedger(tmp_path / "r.sqlite").raise_unconfirmed(TUE + timedelta(hours=25))


def test_stage_b_quality_scaling_is_capped() -> None:
    m = manager()
    base = m.evaluate(
        req("XAUUSD.m", Side.BUY, "2392.00", "2412.00", quality=Decimal(3)),
        ctx(xauusd(), "2399.80", "2400.00"),
    )
    assert base.lots == Decimal("0.06")  # stage A ignores quality
    scaled = m.evaluate(
        req("XAUUSD.m", Side.BUY, "2392.00", "2412.00", quality=Decimal(3), stage_b=True),
        ctx(xauusd(), "2399.80", "2400.00"),
    )
    assert scaled.lots == Decimal("0.09")  # capped at 1.5x: 75 / 800


def test_news_gate_blocks() -> None:
    class Block:
        blocked = True
        reason = "US CPI in 20 min"

    class Gate:
        def is_blocked(
            self, symbol: str, t: datetime, *, strategy_id: str | None = None, spread: Decimal | None = None
        ) -> Block:
            return Block()

    d = manager(news=Gate()).evaluate(
        req("XAUUSD.m", Side.BUY, "2392.00", "2412.00"), ctx(xauusd(), "2399.80", "2400.00")
    )
    assert [r.text for r in d.reasons] == ["US CPI in 20 min"]


def test_exotic_and_cent_warnings() -> None:
    spec = eurusd(symbol="USDZAR", base="USD", quote="ZAR", tick_value_ccy="USD")
    d = manager().evaluate(
        req("USDZAR", Side.BUY, "17.90000", "18.30000"),
        ctx(spec, "18.00000", "18.00100", account=acct(is_cent=True)),
    )
    assert any("exotic" in w for w in d.warnings) and any("Cent" in w for w in d.warnings)


# ---------------------------------------------------------------- guardrails


def test_stops_only_tighten() -> None:
    p = pos("EURUSD", Side.BUY, "0.1", "1.08000", "1.07800")
    assert stop_change_error(p, Decimal("1.07900")) is None
    assert "closer" in (stop_change_error(p, Decimal("1.07700")) or "")
    assert stop_change_error(p, None) is not None
    s = pos("EURUSD", Side.SELL, "0.1", "1.08000", "1.08200")
    assert (
        stop_change_error(s, Decimal("1.08300")) is not None
        and stop_change_error(s, Decimal("1.08100")) is None
    )


def test_weekend_flatten_and_presets() -> None:
    fri = datetime(2026, 12, 11, 20, 5, tzinfo=UTC)
    assert weekend_flatten_due(xauusd(), fri) and not weekend_flatten_due(btcusdt(), fri)
    assert not weekend_flatten_due(xauusd(), fri - timedelta(hours=1))
    assert beginner_settings().risk_per_trade == Decimal("0.0025")
    assert max_open_trades_text(RiskSettings()) == (
        "With 0.50% per trade and a 3.0% total cap you can hold 6 trades at once (limit 5)."
    )


async def test_kill_switch_closes_everything_on_paper_within_two_seconds() -> None:
    """Acceptance: kill switch on the paper broker cancels and closes everything in < 2 s."""
    b = PaperBroker([eurusd(), xauusd()], PaperConfig())
    b.feed_bar("EURUSD", flat_bar(TUE, "1.08000"))
    b.feed_bar("XAUUSD.m", flat_bar(TUE, "2400.00"))
    await b.connect()
    for _ in range(3):
        assert (
            await b.place(
                OrderIntent(symbol="EURUSD", side=Side.BUY, lots=Decimal("0.1"), stop_loss=Decimal("1.07"))
            )
        ).ok
    await b.place(OrderIntent(symbol="XAUUSD.m", side=Side.SELL, lots=Decimal("0.05")))
    await b.place(
        OrderIntent(
            symbol="EURUSD", side=Side.BUY, type=OrderType.LIMIT, price=Decimal("1.07"), lots=Decimal("0.1")
        )
    )
    led = RiskLedger()
    report = await kill_switch(b, led)
    assert report.ok and report.seconds < 2
    assert len(report.closed) == 4 and len(report.cancelled) == 1
    assert await b.positions() == [] and await b.orders() == []
    m = RiskManager(led)
    d = m.evaluate(req("XAUUSD.m", Side.BUY, "2392.00", "2412.00"), ctx(xauusd(), "2399.80", "2400.00"))
    assert RejectCode.KILL_SWITCH in codes(d)


async def test_kill_switch_says_so_when_the_platform_does_not_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    b = PaperBroker([eurusd()], PaperConfig())
    b.feed_bar("EURUSD", flat_bar(TUE, "1.08000"))
    await b.connect()
    assert (await b.place(OrderIntent(symbol="EURUSD", side=Side.BUY, lots=Decimal("0.1")))).ok

    async def no_answer() -> Any:
        raise ConnectionLost("did not answer")

    monkeypatch.setattr(b, "orders", no_answer)
    led = RiskLedger()
    report = await kill_switch(b, led)
    assert led.state.kill_switch and set(report.failed) == {"orders"} and len(report.closed) == 1
    monkeypatch.setattr(b, "positions", no_answer)
    assert set((await kill_switch(b, led)).failed) == {"orders", "positions"}


@pytest.mark.parametrize("bad", [Decimal("0.03"), Decimal("0.021")])
def test_hard_cap_cannot_be_configured(bad: Decimal) -> None:
    with pytest.raises(ValueError, match="hard cap"):
        RiskSettings(risk_per_trade=bad)
