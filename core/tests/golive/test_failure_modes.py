"""T26: the mistakes found in the reviewed bot, turned into tests this bot must pass."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.connectors.mt5 import mapping as m
from app.connectors.mt5.server_time import ServerClock
from app.connectors.paper import PaperBroker, PaperConfig
from app.domain import AutonomyLevel, ErrorCode, OrderIntent, OrderType, RiskSettings, Side, Timeframe
from app.execution import ExecutionEngine, ManagedOrder, OrderState, PermissionStore
from app.execution.store import OrderStore
from app.journal import TradeJournal
from app.lab.backtest.engine import BacktestConfig, Market, run_backtest
from app.news.calendar import Calendar
from app.news.risk import EventRiskFilter
from app.news.sources import Mt5CalendarFile
from app.risk import RiskLedger, RiskManager, TradeRequest, weekend_flatten_due
from app.strategies.library.trend import TurtleBreakout
from tests.connectors.fake_exchange import FakeExchange
from tests.connectors.fake_mt5 import FakeMt5
from tests.connectors.test_crypto_connector import buy as buy_coin
from tests.connectors.test_crypto_connector import connected
from tests.connectors.test_mt5_connector import make as mt5
from tests.execution.test_execution import QUOTE_TIME, TUE, Clock, broker
from tests.factories import flat_bar, xauusd
from tests.news.test_calendar import LONG_MIN, write_mt5_export

GMT3 = timedelta(hours=3)


# ---------------------------------------------------------------- broker server time is not UTC


async def test_news_pause_and_weekend_cutoff_use_utc_on_a_gmt3_broker(tmp_path: Path) -> None:
    """US inflation at 12:30 UTC is 15:30 on the broker's clock. A bot that mixes them up pauses three hours late."""
    release = datetime(2026, 7, 14, 12, 30, tzinfo=UTC)
    exported = datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    f = tmp_path / "tc_calendar.csv"
    write_mt5_export(f, [{"id": 1, "server": int((release + GMT3).timestamp()), "actual": LONG_MIN, "forecast": 3_000_000,
                          "previous": 3_100_000, "name": "CPI y/y", "unit": 1,
                          "exp_server": int((exported + GMT3).timestamp()), "exp_gmt": int(exported.timestamp())}])  # fmt: skip
    cal = Calendar(Mt5CalendarFile(f), now=lambda: exported)
    await cal.refresh()
    gate = EventRiskFilter(cal)
    # ``event`` names the release; the fail-closed rule (an old calendar) blocks without one
    early, late = (gate.is_blocked("XAUUSD", t) for t in (release - timedelta(minutes=5), release + GMT3))
    assert early.event is not None and early.event.time_utc == release
    assert late.event is None

    clock = ServerClock(GMT3, verified=True)
    friday_2230_on_the_broker = datetime(2026, 12, 11, 22, 30, tzinfo=UTC).timestamp()
    at = clock.to_utc(int(friday_2230_on_the_broker))
    assert at == datetime(2026, 12, 11, 19, 30, tzinfo=UTC)
    assert not weekend_flatten_due(xauusd(), at)  # 19:30 UTC: the cut-off is 20:00 UTC
    assert weekend_flatten_due(xauusd(), at + timedelta(minutes=30))


# ---------------------------------------------------------------- spot crypto needs a stop on the exchange


async def test_spot_crypto_never_opens_without_a_stop_on_the_exchange() -> None:
    fake = FakeExchange()
    c = await connected(fake)
    ack = await c.place(buy_coin(stop_loss=None))
    assert not ack.ok and ack.error is ErrorCode.INVALID_STOPS
    assert fake.created == [], "nothing may reach the exchange"


async def test_the_exchange_still_holds_the_stop_after_the_app_is_killed() -> None:
    """Kill the app in the middle of a trade: the stop is an order at the exchange, so the trade stays protected."""
    fake = FakeExchange()
    c = await connected(fake)
    assert (await c.place(buy_coin())).ok
    del c  # no clean shutdown, no more code of ours runs
    stops = [o for o in fake.orders.values() if o["stopLoss"] and o["status"] == "open"]
    assert len(stops) == 1 and stops[0]["side"] == "sell" and stops[0]["triggerPrice"] == 59000.0


async def test_spot_crypto_is_sold_again_when_the_exchange_refuses_the_stop() -> None:
    import ccxt.async_support as ccxt

    fake = FakeExchange()
    c = await connected(fake)
    real = fake.create_order

    async def no_stops(*a: Any, **kw: Any) -> dict[str, Any]:
        params = a[5] if len(a) > 5 else kw.get("params") or {}
        if params.get("stopLossPrice"):
            raise ccxt.InvalidOrder("stop refused")
        return await real(*a, **kw)

    fake.create_order = no_stops  # type: ignore[method-assign]
    ack = await c.place(buy_coin())
    assert not ack.ok
    assert await c.positions() == []


# ---------------------------------------------------------------- the broker closes first, the app is off


def _engine(
    folder: Path, live: Any, *, journal: TradeJournal | None = None, clock: Clock | None = None
) -> ExecutionEngine:
    clock = clock or Clock(QUOTE_TIME)
    perms = PermissionStore("a", folder / "permissions.sqlite")
    perms.set_account_mode(AutonomyLevel.APPROVE, clock())
    return ExecutionEngine(
        live=live, paper=broker(), risk=RiskManager(RiskLedger(folder / "ledger.sqlite")), permissions=perms,
        data_dir=folder, clock=clock, journal=journal, store=OrderStore(folder / "orders.sqlite"), live_account="x:1",
    )  # fmt: skip


async def test_a_stop_hit_while_the_app_was_off_is_journalled_once_at_the_brokers_price(
    tmp_path: Path,
) -> None:
    fake = FakeMt5()
    conn = mt5(fake)
    await conn.connect()
    q = await conn.quote("EURUSD")
    clock = Clock(fake.now)
    journal = TradeJournal(tmp_path / "state.db")
    e = _engine(tmp_path, conn, journal=journal, clock=clock)
    req = TradeRequest(symbol="EURUSD", side=Side.BUY, stop=q.bid - Decimal("0.00300"), target=q.ask + Decimal("0.00600"),
                       strategy_id="user:mine")  # fmt: skip
    order = await e.submit(req)
    order = await e.approve(order.client_order_id)
    assert order.state is OrderState.FILLED, order.reasons
    await e.reconcile()

    # the app is off; the broker closes the trade at its stop
    ticket = int(order.position_id or 0)
    fake.hit_stop(ticket)
    sent = len(fake.requests)
    clock.t += timedelta(minutes=30)
    fake.now += timedelta(minutes=30)

    again = mt5(fake)
    await again.connect()
    e2 = _engine(tmp_path, again, journal=journal, clock=clock)
    rep = await e2.reconcile()
    assert rep.closed == [str(ticket)] and rep.mismatches == []
    (t,) = journal.trades()
    assert t.exit == req.stop and t.net < 0, "the broker's own price and result"
    assert t.planned_stop == req.stop
    assert e2.orders[order.client_order_id].state is OrderState.CLOSED
    assert e2.risk.ledger.state.losses_today == 1, "the loss counts for today's limits"
    assert len(fake.requests) == sent, "no close order may be sent for a trade that is already closed"
    assert (await e2.reconcile()).closed == []
    assert len(journal.trades()) == 1


async def test_after_a_restart_the_app_knows_its_own_mt5_trades(tmp_path: Path) -> None:
    """MetaTrader returns only a short tag. STOP_ALL must still find the app's trade, and only that one."""
    fake = FakeMt5()
    conn = mt5(fake)
    await conn.connect()
    q = await conn.quote("EURUSD")
    e = _engine(tmp_path, conn, clock=Clock(fake.now))
    req = TradeRequest(
        symbol="EURUSD", side=Side.BUY, stop=q.bid - Decimal("0.00300"), target=q.ask + Decimal("0.00600")
    )
    order = await e.submit(req)
    order = await e.approve(order.client_order_id)
    by_hand = fake._deal(
        {"action": m.TRADE_ACTION_DEAL, "symbol": "EURUSD", "volume": 0.01, "type": m.ORDER_TYPE_BUY}
    )

    again = mt5(fake)
    await again.connect()
    e2 = _engine(tmp_path, again, clock=Clock(fake.now))
    rep = await e2.reconcile()
    assert rep.adopted == [str(by_hand.order)]
    (tmp_path / "STOP_ALL").touch()
    assert (await e2.reconcile()).stop_all_closed == [order.position_id]
    assert set(fake.positions) == {by_hand.order}


async def test_killed_while_sending_finds_the_trade_and_never_sends_twice(tmp_path: Path) -> None:
    fake = FakeMt5()
    conn = mt5(fake)
    await conn.connect()
    q = await conn.quote("EURUSD")
    e = _engine(tmp_path, conn, clock=Clock(fake.now))
    order = await e.submit(TradeRequest(symbol="EURUSD", side=Side.BUY, stop=q.bid - Decimal("0.00300"),
                                        target=q.ask + Decimal("0.00600")))  # fmt: skip

    class Killed(BaseException):
        pass

    async def die(_: OrderIntent) -> Any:
        await conn._place_new(_)
        raise Killed  # the broker got the order, the process is gone before the answer

    e.live.place = die  # type: ignore[union-attr, method-assign]
    with pytest.raises(Killed):
        await e.approve(order.client_order_id)
    assert len(fake.positions) == 1

    again = mt5(fake)
    await again.connect()
    e2 = _engine(tmp_path, again, clock=Clock(fake.now))
    assert e2.orders[order.client_order_id].state is OrderState.UNKNOWN
    await e2.reconcile()
    found = e2.orders[order.client_order_id]
    assert found.state is OrderState.FILLED and found.position_id == str(next(iter(fake.positions)))
    assert len(fake.positions) == 1


async def test_accounts_never_see_each_others_orders(tmp_path: Path) -> None:
    store = OrderStore(tmp_path / "o.sqlite")
    o = ManagedOrder(intent=OrderIntent(symbol="EURUSD", side=Side.BUY, lots=Decimal("0.1")), mode=AutonomyLevel.AUTO,
                     state=OrderState.FILLED, created_at=TUE, position_id="7")  # fmt: skip
    store.save_order("broker-a:1", o, Decimal("12.5"), Decimal("0.005"))
    again = OrderStore(tmp_path / "o.sqlite")
    assert again.load_orders("broker-b:2") == []
    ((back, risk, pct),) = again.load_orders("broker-a:1")
    assert back == o and (risk, pct) == (Decimal("12.5"), Decimal("0.005"))


# ---------------------------------------------------------------- waiting orders


async def test_a_waiting_order_that_fills_is_followed_to_its_end(tmp_path: Path) -> None:
    live = broker()
    await live.connect()
    journal = TradeJournal(tmp_path / "state.db")
    e = _engine(tmp_path, live, journal=journal)
    req = TradeRequest(symbol="EURUSD", side=Side.BUY, entry=Decimal("1.07900"), order_type=OrderType.LIMIT,
                       stop=Decimal("1.07700"), target=Decimal("1.08300"))  # fmt: skip
    order = await e.submit(req)
    order = await e.approve(order.client_order_id)
    assert order.state is OrderState.ACKED, order.reasons
    await e.reconcile()
    assert order.state is OrderState.ACKED
    live.feed_bar("EURUSD", flat_bar(TUE + timedelta(minutes=1), "1.07880"))
    await e.reconcile()
    assert order.state is OrderState.FILLED and order.position_id
    live.feed_bar("EURUSD", flat_bar(TUE + timedelta(minutes=3), "1.07600"))
    e.clock = Clock(TUE + timedelta(minutes=5))
    await e.reconcile()
    assert order.state is OrderState.CLOSED and len(journal.trades()) == 1


async def test_a_waiting_order_that_fills_and_stops_between_two_looks_is_journalled(tmp_path: Path) -> None:
    live = broker()
    await live.connect()
    journal = TradeJournal(tmp_path / "state.db")
    e = _engine(tmp_path, live, journal=journal)
    order = await e.submit(TradeRequest(symbol="EURUSD", side=Side.BUY, entry=Decimal("1.07900"), order_type=OrderType.LIMIT,
                                        stop=Decimal("1.07700"), target=Decimal("1.08300")))  # fmt: skip
    await e.approve(order.client_order_id)
    live.feed_bar("EURUSD", flat_bar(TUE + timedelta(minutes=2), "1.07880"))
    live.feed_bar("EURUSD", flat_bar(TUE + timedelta(minutes=3), "1.07600"))
    assert await live.positions() == []
    e.clock = Clock(TUE + timedelta(minutes=5))
    await e.reconcile()
    (t,) = journal.trades()
    assert order.state is OrderState.CLOSED and t.net < 0 and t.planned_stop == Decimal("1.07700")
    assert e.risk.ledger.state.losses_today == 1


async def test_a_waiting_order_cancelled_at_the_platform_is_dropped(tmp_path: Path) -> None:
    live = broker()
    await live.connect()
    e = _engine(tmp_path, live)
    order = await e.submit(TradeRequest(symbol="EURUSD", side=Side.BUY, entry=Decimal("1.07900"), order_type=OrderType.LIMIT,
                                        stop=Decimal("1.07700"), target=Decimal("1.08300")))  # fmt: skip
    await e.approve(order.client_order_id)
    await live.cancel(str(order.order_id))
    await e.reconcile()
    assert order.state is OrderState.CANCELLED


# ---------------------------------------------------------------- sizes and instruments


async def test_a_50_dollar_account_is_refused_instead_of_rounded_up(tmp_path: Path) -> None:
    b = PaperBroker(
        [xauusd()], PaperConfig(starting_balance=Decimal(50), default_spread_points={"XAUUSD.m": 20})
    )
    b.feed_bar("XAUUSD.m", flat_bar(TUE, "2400.00"))
    await b.connect()
    ledger = RiskLedger()
    ledger.state.settings = RiskSettings()
    perms = PermissionStore("a")
    perms.set_account_mode(AutonomyLevel.PAPER, QUOTE_TIME)
    e = ExecutionEngine(live=None, paper=b, risk=RiskManager(ledger), permissions=perms, data_dir=tmp_path,
                        clock=lambda: QUOTE_TIME)  # fmt: skip
    o = await e.submit(
        TradeRequest(symbol="XAUUSD.m", side=Side.BUY, stop=Decimal("2385"), target=Decimal("2430"))
    )
    assert o.state is OrderState.REJECTED and await b.positions() == []
    assert any("smallest" in r or "minimum" in r for r in o.reasons), o.reasons


def test_a_backtest_refuses_prices_of_another_instrument() -> None:
    """Gold futures stand in for spot gold in many free data sets; their prices are not the ones you trade."""
    from app.selftest import synthetic_market

    df = synthetic_market(400)
    df.attrs["instrument"] = "GC=F"
    with pytest.raises(ValueError, match="GC=F"):
        run_backtest(TurtleBreakout(), Market(xauusd(), df), BacktestConfig(Timeframe.D1))
    df.attrs["instrument"] = "XAUUSD"
    run_backtest(TurtleBreakout(), Market(xauusd(), df), BacktestConfig(Timeframe.D1))


def test_first_real_trades_stay_small_whatever_the_settings() -> None:
    rm = RiskManager(RiskLedger())
    rm.ledger.state.settings = RiskSettings(risk_per_trade=Decimal("0.02"))
    req = TradeRequest(symbol="EURUSD", side=Side.BUY, stop=Decimal("1.07"))
    assert rm.risk_fraction(req) == Decimal("0.02")
    rm.cap = Decimal("0.0025")
    assert rm.risk_fraction(req) == Decimal("0.0025")
