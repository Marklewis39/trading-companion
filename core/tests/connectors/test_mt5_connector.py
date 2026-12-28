"""MT5 connector against the fake MT5: conformance suite plus the T03 safety rules."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace as NS

import pytest

from app.connectors import Connector, create
from app.connectors.errors import AuthFailed, ConnectionLost, UnknownError
from app.connectors.mt5 import Mt5Connector, Mt5Settings
from app.connectors.mt5 import mapping as m
from app.domain import ErrorCode, OrderIntent, OrderStatus, Side, Timeframe
from tests.connectors.conformance import ConnectorConformance
from tests.connectors.fake_mt5 import NOW, FakeMt5, server_epoch


def make(fake: FakeMt5, **settings: object) -> Mt5Connector:
    return Mt5Connector(Mt5Settings.model_validate(settings), api=fake, now=lambda: fake.now)


@pytest.fixture
async def fake_conn() -> AsyncIterator[tuple[FakeMt5, Mt5Connector]]:
    fake = FakeMt5()
    c = make(fake)
    await c.connect()
    yield fake, c
    await c.disconnect()


def buy(**kw: object) -> OrderIntent:
    base: dict[str, object] = {
        "symbol": "EURUSD",
        "side": Side.BUY,
        "lots": Decimal("0.1"),
        "stop_loss": Decimal("1.07500"),
    }
    base.update(kw)
    return OrderIntent.model_validate(base)


class TestMt5HedgingConformance(ConnectorConformance):
    @pytest.fixture
    async def connector(self) -> AsyncIterator[Connector]:
        c = make(FakeMt5(hedging=True))
        await c.connect()
        yield c
        await c.disconnect()


class TestMt5NettingConformance(ConnectorConformance):
    @pytest.fixture
    async def connector(self) -> AsyncIterator[Connector]:
        c = make(FakeMt5(hedging=False))
        await c.connect()
        yield c
        await c.disconnect()


async def test_connect_reads_account_and_server_clock(fake_conn: tuple[FakeMt5, Mt5Connector]) -> None:
    _, c = fake_conn
    assert c.is_demo and c.hedging and c.account_currency == "USD"
    assert c.clock.mode == "ny_close" and c.clock.verified
    acct = await c.account()
    assert acct.equity == Decimal("10000.0") and acct.trade_allowed


async def test_not_logged_in_gives_plain_message() -> None:
    c = make(FakeMt5(logged_in=False))
    with pytest.raises(AuthFailed, match="not logged in"):
        await c.connect()
    assert Mt5Connector._active is None


async def test_only_one_connection_per_process(fake_conn: tuple[FakeMt5, Mt5Connector]) -> None:
    other = make(FakeMt5())
    with pytest.raises(UnknownError, match="one MT5 connection"):
        await other.connect()


async def test_registry_creates_mt5_connector() -> None:
    fake = FakeMt5()
    c = create("mt5", api=fake, now=lambda: fake.now)
    assert isinstance(c, Mt5Connector)


async def test_real_account_is_read_only_unless_live_allowed() -> None:
    fake = FakeMt5(trade_mode=m.ACCOUNT_TRADE_MODE_REAL)
    c = make(fake)
    await c.connect()
    try:
        assert (await c.account()).equity > 0  # reading is fine
        ack = await c.place(buy())
        assert ack.error is ErrorCode.PERMISSION_DENIED and "REAL-money" in ack.message
        assert fake.requests == []
    finally:
        await c.disconnect()


async def test_algo_trading_switched_off_is_explained() -> None:
    fake = FakeMt5(algo_trading=False)
    c = make(fake)
    await c.connect()
    try:
        ack = await c.place(buy())
        assert ack.error is ErrorCode.PERMISSION_DENIED and "Algo Trading" in ack.message
    finally:
        await c.disconnect()


async def test_orders_without_stop_loss_are_refused(fake_conn: tuple[FakeMt5, Mt5Connector]) -> None:
    fake, c = fake_conn
    ack = await c.place(buy(stop_loss=None))
    assert ack.error is ErrorCode.INVALID_STOPS and "stop loss" in ack.message
    assert fake.requests == []


async def test_request_is_rounded_and_tagged(fake_conn: tuple[FakeMt5, Mt5Connector]) -> None:
    fake, c = fake_conn
    intent = buy(stop_loss=Decimal("1.075004"), take_profit=Decimal("1.0850049"))
    ack = await c.place(intent)
    assert ack.ok and ack.fill_price == Decimal("1.08012")
    req = fake.requests[-1]
    assert req["sl"] == 1.075 and req["tp"] == 1.085
    assert req["comment"] == m.order_tag(intent.client_order_id)
    assert req["type_filling"] == m.ORDER_FILLING_FOK
    (pos,) = await c.positions()
    assert pos.client_order_id == intent.client_order_id and pos.origin == "app"


async def test_timeout_is_resolved_by_looking_up_the_tag(fake_conn: tuple[FakeMt5, Mt5Connector]) -> None:
    fake, c = fake_conn
    fake.forced.append((m.RETCODE_TIMEOUT, True))  # order executed, but the answer was a timeout
    ack = await c.place(buy())
    assert ack.ok and ack.status is OrderStatus.FILLED and ack.position_id
    assert len(fake.requests) == 1  # found at the broker: nothing re-sent


async def test_no_answer_and_nothing_found_raises(fake_conn: tuple[FakeMt5, Mt5Connector]) -> None:
    fake, c = fake_conn
    fake.forced.append(None)
    with pytest.raises(ConnectionLost, match="nothing was found"):
        await c.place(buy())


async def test_broker_rejection_is_mapped(fake_conn: tuple[FakeMt5, Mt5Connector]) -> None:
    fake, c = fake_conn
    fake.forced.append(10019)
    ack = await c.place(buy())
    assert ack.error is ErrorCode.INSUFFICIENT_MARGIN


async def test_modify_keeps_the_value_not_given(fake_conn: tuple[FakeMt5, Mt5Connector]) -> None:
    fake, c = fake_conn
    ack = await c.place(buy(take_profit=Decimal("1.09000")))
    assert ack.position_id
    res = await c.modify(ack.position_id, stop_loss=Decimal("1.07700"))
    assert res.ok
    assert fake.requests[-1]["tp"] == 1.09  # not 0.0, which MT5 would treat as "remove the target"


async def test_a_frozen_trade_is_not_changed_but_can_still_be_closed(
    fake_conn: tuple[FakeMt5, Mt5Connector],
) -> None:
    """Freeze level: the broker refuses changes while the price is close to the stop, so nothing is sent."""
    fake, c = fake_conn
    ack = await c.place(buy(take_profit=Decimal("1.09000")))
    assert ack.position_id
    spec = await c.spec("EURUSD")
    bid = (await c.quote("EURUSD")).bid
    stop = Decimal(repr(fake.positions[int(ack.position_id)].sl))
    away = int((bid - stop) / spec.point)
    for freeze, ok in ((away, True), (away + 1, False)):
        c._specs["EURUSD"] = spec.model_copy(update={"freeze_level_points": freeze})
        sent = len(fake.requests)
        res = await c.modify(ack.position_id, take_profit=Decimal("1.09500"))
        assert res.ok is ok and len(fake.requests) == sent + ok
    assert res.error is ErrorCode.INVALID_STOPS and "too close to the stop loss" in res.message
    assert (await c.close(ack.position_id)).ok  # the broker decides about closing, never this check


async def test_closing_a_vanished_position_sends_nothing(fake_conn: tuple[FakeMt5, Mt5Connector]) -> None:
    fake, c = fake_conn
    ack = await c.place(buy())
    assert ack.position_id
    fake.hit_stop(int(ack.position_id))
    sent = len(fake.requests)
    res = await c.close(ack.position_id)
    assert res.error is ErrorCode.NOT_FOUND
    assert len(fake.requests) == sent


async def test_outcome_comes_from_broker_deals(fake_conn: tuple[FakeMt5, Mt5Connector]) -> None:
    fake, c = fake_conn
    ack = await c.place(buy())
    assert ack.position_id
    assert await c.position_outcome(ack.position_id) is None  # still open
    fake.hit_stop(int(ack.position_id))
    out = await c.position_outcome(ack.position_id)
    assert out is not None
    assert out.reason == "stop_loss" and out.close_price == Decimal("1.07500")
    assert out.net_profit == Decimal("-51.2")  # 51.2 pips x $1 at 0.1 lots


async def test_bars_are_utc_and_the_forming_bar_is_dropped(fake_conn: tuple[FakeMt5, Mt5Connector]) -> None:
    fake, c = fake_conn
    rows = []
    for i in range(4):  # last one is still forming at NOW
        t = NOW - timedelta(minutes=45) + timedelta(minutes=15 * i)
        rows.append(dict(time=server_epoch(t), open=1.08, high=1.081, low=1.079, close=1.0805,
                         tick_volume=100, spread=12, real_volume=0))  # fmt: skip
    fake.rates[("EURUSD", m.TIMEFRAMES[Timeframe.M15])] = rows
    bars = await c.get_bars("EURUSD", Timeframe.M15, NOW - timedelta(hours=1), NOW + timedelta(hours=1))
    assert [b.ts_open for b in bars] == [
        NOW - timedelta(minutes=45),
        NOW - timedelta(minutes=30),
        NOW - timedelta(minutes=15),
    ]
    assert bars[0].spread == Decimal("0.00012")


async def test_cent_account_reports_real_currency() -> None:
    fake = FakeMt5(currency="USC")
    c = make(fake)
    await c.connect()
    try:
        acct = await c.account()
        assert acct.currency == "USD" and acct.is_cent and acct.balance == Decimal("100")
        spec = await c.spec("XAUUSDm")
        assert spec.tick_value == Decimal("0.01") and spec.canonical == "XAUUSD"
    finally:
        await c.disconnect()


async def test_a_wrong_tick_value_is_replaced_by_the_brokers_own_calculation(
    fake_conn: tuple[FakeMt5, Mt5Connector],
) -> None:
    """HFM's GER40: one point is a euro, reported as if it were a dollar. Sizes and fees must use the real value."""
    fake, c = fake_conn
    good = await c.spec("EURUSD")
    assert good.tick_value == Decimal("1.0")  # agrees with the calculator: left exactly as reported
    info = fake.symbols["EURUSD"]
    info.true_tick_value = 1.0675
    info.swap_mode, info.swap_long, info.currency_margin = 3, -4.0, info.currency_profit
    info.trade_contract_size = 1 / info.trade_tick_size
    c.account_currency = "GBP"
    spec = await c.spec("EURUSD", refresh=True)
    assert float(spec.tick_value) == pytest.approx(1.0675, rel=1e-3)
    assert float(spec.swap_long) == pytest.approx(-4.0 * 1.0675, rel=1e-3)


async def test_symbol_closed_by_broker_is_refused(fake_conn: tuple[FakeMt5, Mt5Connector]) -> None:
    fake, c = fake_conn
    fake.symbols["EURUSD"].trade_mode = m.SYMBOL_TRADE_MODE_CLOSEONLY
    ack = await c.place(buy())
    assert ack.error is ErrorCode.PERMISSION_DENIED


async def test_track_record_pairs_deals_and_separates_deposits(
    fake_conn: tuple[FakeMt5, Mt5Connector],
) -> None:
    """T18: the whole account history, read-only, with an inferred starting balance."""
    fake, c = fake_conn
    t = server_epoch(NOW)

    def deal(
        pos: int, kind: int, entry: int, vol: float, price: float, profit: float, at: int, **kw: object
    ) -> NS:
        return NS(**({"ticket": at, "order": 0, "position_id": pos, "symbol": "EURUSD", "type": kind, "entry": entry,
                      "volume": vol, "price": price, "profit": profit, "commission": -1.0, "swap": 0.0, "fee": 0.0,
                      "reason": 0, "time": t - at, "comment": ""} | kw))  # fmt: skip

    fake.deals = [
        deal(0, 2, 0, 0, 0, 5_000.0, 900, symbol="", commission=0.0),  # deposit
        deal(1, 0, 0, 0.2, 1.10, 0.0, 800),
        deal(1, 1, 1, 0.1, 1.11, 100.0, 700),
        deal(1, 1, 1, 0.1, 1.09, -100.0, 600, reason=4),  # stop-loss
        deal(0, 7, 0, 0, 0, -3.0, 500, symbol="", commission=0.0),  # commission charged later
        deal(9, 1, 1, 0.1, 1.09, -10.0, 400),  # its opening is no longer in the history
    ]
    fake.old_orders = [NS(position_id=1, sl=1.09)]
    sent = len(fake.requests)
    h = await c.track_record()
    (tr,) = h.trades
    assert (tr.lots, tr.open_price, tr.close_price, tr.stop, tr.stopped_out) == (
        pytest.approx(0.2), pytest.approx(1.10), pytest.approx(1.10), 1.09, True)  # fmt: skip
    assert tr.net == pytest.approx(-6.0) and [f.amount for f in h.flows] == [5_000.0]
    assert h.start_balance == pytest.approx(10_000 - 5_000 + 6.0)
    assert any("1 trade(s) were left out" in n for n in h.notes) and len(fake.requests) == sent


async def test_no_answer_is_never_read_as_no_trades(
    fake_conn: tuple[FakeMt5, Mt5Connector], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, c = fake_conn
    assert (await c.place(buy())).ok
    for fn in ("positions_get", "orders_get", "history_deals_get"):
        monkeypatch.setattr(fake, fn, lambda *a, **k: None)  # what MT5 returns when it could not look
    now = c._now()
    for ask in (c.positions(), c.orders(), c.history(now - timedelta(days=1), now)):
        with pytest.raises(ConnectionLost, match="did not answer"):
            await ask
