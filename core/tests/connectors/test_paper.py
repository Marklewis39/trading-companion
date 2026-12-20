"""Paper broker: conformance suite plus the fill/cost/margin scenarios from docs/tasks/T02."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from app.connectors import Connector
from app.connectors.paper import PaperBroker, PaperConfig, SqliteStateStore
from app.domain import (
    CloseReason,
    DealKind,
    ErrorCode,
    OrderIntent,
    OrderStatus,
    OrderType,
    PositionMode,
    Side,
)
from tests.connectors.conformance import ConnectorConformance
from tests.factories import bar, btc_perp, btcusdt, eurusd, flat_bar

TUE = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)  # Tuesday, FX market open
MIN = timedelta(minutes=1)


def broker(**cfg: object) -> PaperBroker:
    b = PaperBroker([eurusd()], PaperConfig.model_validate(cfg))
    b.feed_bar("EURUSD", flat_bar(TUE, "1.08000"))
    return b


def buy(lots: str = "0.1", **kw: object) -> OrderIntent:
    return OrderIntent.model_validate({"symbol": "EURUSD", "side": Side.BUY, "lots": Decimal(lots), **kw})


class TestPaperConformance(ConnectorConformance):
    @pytest.fixture
    async def connector(self) -> AsyncIterator[Connector]:
        b = broker(default_spread_points={"EURUSD": 12})
        await b.connect()
        yield b
        await b.disconnect()


def test_tuesday_fixture_is_a_weekday() -> None:
    assert TUE.weekday() == 1


async def test_market_buy_pays_spread_slippage_and_commission() -> None:
    b = broker(default_spread_points={"EURUSD": 12}, slippage_points=2, commission_per_lot_side="3.5")
    ack = await b.place(buy("1"))
    assert ack.fill_price == Decimal("1.08014")  # ask 1.08012 + 2 points
    assert b.state.balance == Decimal("9996.5")
    acct = await b.account()
    assert acct.equity == Decimal("9996.5") + Decimal("-0.00014") * 100_000  # marked at bid


async def test_stop_loss_gap_fills_at_gap_price() -> None:
    b = broker()
    await b.place(buy(stop_loss=Decimal("1.07900")))
    b.feed_bar("EURUSD", bar(TUE + MIN, "1.07800", "1.07850", "1.07750", "1.07800"))
    assert not b.state.positions
    exit_deal = next(d for d in b.state.deals if d.kind is DealKind.EXIT)
    assert exit_deal.price == Decimal("1.07800") and exit_deal.reason is CloseReason.STOP_LOSS
    assert b.state.balance == Decimal("9980")  # 20 pips x $1/pip at 0.1 lots


async def test_stop_and_target_in_same_bar_assumes_stop_first() -> None:
    b = broker()
    await b.place(buy(stop_loss=Decimal("1.07900"), take_profit=Decimal("1.08100")))
    b.feed_bar("EURUSD", bar(TUE + MIN, "1.08000", "1.08200", "1.07800", "1.08000"))
    assert b.state.balance == Decimal("9990")


async def test_take_profit_fills_at_target() -> None:
    b = broker()
    await b.place(buy(stop_loss=Decimal("1.07900"), take_profit=Decimal("1.08100")))
    b.feed_bar("EURUSD", bar(TUE + MIN, "1.08050", "1.08120", "1.08040", "1.08100"))
    assert b.state.balance == Decimal("10010")


async def test_buy_limit_fills_at_limit_or_better_on_gap() -> None:
    b = broker()
    a1 = await b.place(buy(type=OrderType.LIMIT, price=Decimal("1.07950")))
    a2 = await b.place(buy(type=OrderType.LIMIT, price=Decimal("1.07800")))
    b.feed_bar("EURUSD", bar(TUE + MIN, "1.08000", "1.08000", "1.07940", "1.07960"))
    assert b.state.acks[a1.client_order_id].fill_price == Decimal("1.07950")
    b.feed_bar("EURUSD", bar(TUE + 2 * MIN, "1.07700", "1.07750", "1.07650", "1.07700"))  # gap down
    filled = b.state.acks[a2.client_order_id]
    assert filled.status is OrderStatus.FILLED and filled.fill_price == Decimal("1.07700")


async def test_pending_order_side_is_validated() -> None:
    b = broker()
    ack = await b.place(buy(type=OrderType.LIMIT, price=Decimal("1.08100")))
    assert ack.error is ErrorCode.INVALID_ORDER


async def test_pending_order_expires() -> None:
    b = broker()
    ack = await b.place(buy(type=OrderType.LIMIT, price=Decimal("1.07000"), expires_at=TUE + 5 * MIN))
    b.advance_to(TUE + 10 * MIN)
    assert not b.state.orders
    assert b.state.acks[ack.client_order_id].status is OrderStatus.EXPIRED


async def test_swap_is_charged_nightly_and_triple_on_wednesday() -> None:
    b = broker()
    await b.place(buy(lots="0.1"))  # opened Tuesday 10:00 UTC
    b.feed_bar("EURUSD", flat_bar(TUE + timedelta(days=2), "1.08000"))  # Thursday
    swaps = [d.swap for d in b.state.deals if d.kind is DealKind.SWAP]
    # Tuesday night x1 + Wednesday night x3 at -7.5 per lot per night, 0.1 lots
    assert swaps == [Decimal("-0.75"), Decimal("-2.25")]
    assert b.state.balance == Decimal("9997")


async def test_market_closed_at_weekend_but_crypto_trades() -> None:
    fri = datetime(2026, 12, 11, 21, 58, tzinfo=UTC)  # Friday 16:58 New York
    b = PaperBroker([eurusd()], PaperConfig())
    b.feed_bar("EURUSD", flat_bar(fri, "1.08000"))
    assert (await b.place(buy())).ok
    b.advance_to(fri + timedelta(hours=1))
    assert (await b.place(buy())).error is ErrorCode.MARKET_CLOSED

    c = PaperBroker([btcusdt()], PaperConfig(currency="USDT", position_mode=PositionMode.NETTING))
    c.feed_bar("BTC/USDT", flat_bar(datetime(2026, 12, 12, 12, tzinfo=UTC), "60000"))  # Saturday
    ack = await c.place(OrderIntent(symbol="BTC/USDT", side=Side.BUY, lots=Decimal("0.01")))
    assert ack.ok


async def test_spot_crypto_cannot_be_shorted_but_can_be_sold() -> None:
    c = PaperBroker([btcusdt()], PaperConfig(currency="USDT", position_mode=PositionMode.NETTING))
    c.feed_bar("BTC/USDT", flat_bar(TUE, "60000"))
    short = await c.place(OrderIntent(symbol="BTC/USDT", side=Side.SELL, lots=Decimal("0.01")))
    assert short.error is ErrorCode.INVALID_ORDER
    await c.place(OrderIntent(symbol="BTC/USDT", side=Side.BUY, lots=Decimal("0.02")))
    sell = await c.place(OrderIntent(symbol="BTC/USDT", side=Side.SELL, lots=Decimal("0.01")))
    assert sell.ok
    assert next(iter(c.state.positions.values())).lots == Decimal("0.01")


async def test_netting_averages_reduces_and_reverses() -> None:
    b = broker(position_mode=PositionMode.NETTING)
    await b.place(buy("0.1"))
    b.feed_bar("EURUSD", flat_bar(TUE + MIN, "1.08100"))
    await b.place(buy("0.1"))
    (pos,) = b.state.positions.values()
    assert pos.lots == Decimal("0.2") and pos.open_price == Decimal("1.08050")

    await b.place(OrderIntent(symbol="EURUSD", side=Side.SELL, lots=Decimal("0.1")))
    assert b.state.balance == Decimal("10005")
    await b.place(OrderIntent(symbol="EURUSD", side=Side.SELL, lots=Decimal("0.3")))
    (pos,) = b.state.positions.values()
    assert pos.side is Side.SELL and pos.lots == Decimal("0.2")
    assert b.state.balance == Decimal("10010")


async def test_hedging_keeps_separate_positions() -> None:
    b = broker()
    await b.place(buy("0.1"))
    await b.place(OrderIntent(symbol="EURUSD", side=Side.SELL, lots=Decimal("0.1")))
    assert len(b.state.positions) == 2


async def test_insufficient_margin_and_stop_out() -> None:
    b = broker(starting_balance="1000")
    assert (await b.place(buy("2"))).error is ErrorCode.INSUFFICIENT_MARGIN
    assert (await b.place(buy("0.2"))).ok  # needs about $720 margin at 1:30
    b.feed_bar("EURUSD", bar(TUE + MIN, "1.08000", "1.08000", "1.04000", "1.04500"))
    assert not b.state.positions
    out = next(d for d in b.state.deals if d.kind is DealKind.EXIT)
    assert out.reason is CloseReason.STOP_OUT
    assert b.state.balance == Decimal("300")


async def test_perpetual_funding_is_paid_by_longs_when_rate_positive() -> None:
    b = PaperBroker([btc_perp()], PaperConfig(currency="USDT"))
    b.feed_bar("BTC/USDT:USDT", flat_bar(datetime(2026, 12, 9, 7, 0, tzinfo=UTC), "60000"))
    await b.place(OrderIntent(symbol="BTC/USDT:USDT", side=Side.BUY, lots=Decimal("0.1")))
    b.set_funding_rate("BTC/USDT:USDT", Decimal("0.0001"))
    b.advance_to(datetime(2026, 12, 9, 8, 30, tzinfo=UTC))
    assert b.state.balance == Decimal("9999.4")


async def test_state_survives_restart(tmp_path: Path) -> None:
    store = SqliteStateStore(tmp_path / "paper.db")
    b = PaperBroker([eurusd()], PaperConfig(), store=store)
    b.feed_bar("EURUSD", flat_bar(TUE, "1.08000"))
    ack = await b.place(buy(stop_loss=Decimal("1.07000")))

    again = PaperBroker([eurusd()], PaperConfig(), store=SqliteStateStore(tmp_path / "paper.db"))
    (pos,) = await again.positions()
    assert pos.id == ack.position_id and pos.stop_loss == Decimal("1.07000")
    dup = await again.place(buy(client_order_id=ack.client_order_id))
    assert dup.duplicate


async def test_quotes_stream_to_subscribers() -> None:
    b = broker()
    stream = b.stream_quotes(["EURUSD"])
    import asyncio

    nxt = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0)
    await b.on_bar("EURUSD", flat_bar(TUE + MIN, "1.08100"))
    q = await asyncio.wait_for(nxt, 1)
    assert q.symbol == "EURUSD"
    await stream.aclose()


async def test_bars_out_of_order_are_refused() -> None:
    b = broker()
    b.feed_bar("EURUSD", flat_bar(TUE + 5 * MIN, "1.08"))
    with pytest.raises(ValueError, match="before the clock"):
        b.feed_bar("EURUSD", flat_bar(TUE, "1.08"))
