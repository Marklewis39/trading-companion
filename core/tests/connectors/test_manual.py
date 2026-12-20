"""Manual mode (T06): tickets the user answers, with the same rules as a connected account."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.api.devserver import demo_symbols
from app.api.manual_routes import ticket_text
from app.connectors.manual import ManualConnector, ManualError
from app.connectors.manual.connector import Contract
from app.connectors.paper import PaperBroker, PaperConfig
from app.domain import Bar, CloseReason, ErrorCode, OrderIntent, OrderStatus, OrderType, Side

from .conformance import ConnectorConformance

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
GOLD = "XAUUSD.m"


class Clock:
    now = NOW


def prices(bid: str = "2400.00") -> PaperBroker:
    broker = PaperBroker([s for s, *_ in demo_symbols()], PaperConfig(default_spread_points={GOLD: 20}))
    push(broker, bid, NOW)
    return broker


def push(broker: PaperBroker, bid: str, at: datetime) -> None:
    p = Decimal(bid)
    broker.feed_bar(GOLD, Bar(ts_open=at - timedelta(seconds=1), ts_close=at, open=p, high=p, low=p, close=p))


async def manual(
    path: Path | str = ":memory:", clock: type[Clock] = Clock
) -> tuple[ManualConnector, PaperBroker]:
    feed = prices()
    m = ManualConnector(feed, path, now=lambda: clock.now)
    await m.connect()
    return m, feed


def buy(**kw: Any) -> OrderIntent:
    return OrderIntent(**({"symbol": GOLD, "side": Side.BUY, "lots": Decimal("0.10"), "stop_loss": Decimal("2390"),
                           "take_profit": Decimal("2420")} | kw))  # fmt: skip


class ObedientUser(ManualConnector):
    """Does what every ticket says at once, at the price shown: then manual mode must act like any platform."""

    async def _answer(self, ack: Any) -> Any:
        t = self.book.tickets.get(ack.order_id or "")
        if not ack.ok or ack.duplicate or t is None or t.type is not OrderType.MARKET:
            return ack
        await self.done(t.id, price=t.price)
        return ack.model_copy(update={"status": OrderStatus.FILLED, "position_id": t.position_id or t.id,
                                      "fill_price": t.price})  # fmt: skip

    async def place(self, intent: OrderIntent) -> Any:
        return await self._answer(await super().place(intent))

    async def modify(self, *a: Any, **k: Any) -> Any:
        return await self._answer(await super().modify(*a, **k))

    async def close(self, *a: Any, **k: Any) -> Any:
        return await self._answer(await super().close(*a, **k))


class TestManualConformance(ConnectorConformance):
    symbol = GOLD

    @pytest.fixture
    async def connector(self) -> AsyncIterator[ObedientUser]:
        m = ObedientUser(prices(), now=lambda: NOW)
        await m.connect()
        yield m


async def test_nothing_is_a_trade_until_the_user_says_so() -> None:
    m, feed = await manual()
    ack = await m.place(buy())
    assert ack.ok and ack.status is OrderStatus.WORKING and ack.position_id is None
    assert await m.positions() == [] and len(await m.orders()) == 1
    assert (await m.place(buy(client_order_id=ack.client_order_id))).duplicate
    assert ack.order_id is not None
    await m.done(ack.order_id, price=Decimal("2400.50"))  # what the user got, not what the ticket said
    (p,) = await m.positions()
    assert (
        p.open_price == Decimal("2400.50")
        and p.client_order_id == ack.client_order_id
        and await m.orders() == []
    )
    assert await feed.positions() == [] and await feed.orders() == []  # the price source never got an order


async def test_the_ticket_shows_size_and_risk_for_the_users_own_contract() -> None:
    """Same sums as the T01 example: 0.10 lots of gold (100 oz) with a $10 stop loses $100."""
    m, _ = await manual()
    await m.set_account(balance=Decimal(5000))
    ack = await m.place(buy())
    t = m.book.tickets[ack.order_id or ""]
    risk = await m.risk_of(t)
    assert (
        risk is not None and risk[0] == Decimal("102.0") and risk[1] == Decimal("0.0204")
    )  # from the ask, 2400.20
    text = ticket_text(t, risk, "USD")
    assert text.splitlines()[:4] == [
        "BUY XAUUSD now at market",
        "Size: 0.1 lots",
        "Stop loss: 2390",
        "Take profit: 2420",
    ]
    assert "Risk: 102.00 USD (2.04%)" in text and "Valid until" in text
    m.skipped(t.id)
    await m.set_contract(
        GOLD, Contract(contract_size=Decimal(10), lot_min=Decimal("0.1"), lot_step=Decimal("0.1"))
    )
    spec = await m.spec(GOLD)  # a broker whose gold lot is 10 oz
    assert spec.contract_size == 10 and spec.tick_value == Decimal("0.1")
    assert (await m.place(buy(lots=Decimal("0.15")))).error is ErrorCode.INVALID_VOLUME


async def test_typing_mistakes_are_caught() -> None:
    m, _ = await manual()
    ack = await m.place(buy())
    tid = ack.order_id or ""
    for wrong in (None, Decimal("240.05"), Decimal("2385")):
        with pytest.raises(ManualError):
            await m.done(tid, price=wrong)
    assert await m.positions() == [] and tid in m.book.tickets  # still waiting for the right answer
    await m.done(tid, price=Decimal(2400))
    with pytest.raises(ManualError):
        await m.closed(tid, Decimal("24000"))
    with pytest.raises(ManualError):
        await m.done(tid, price=Decimal(2400))  # answered already
    with pytest.raises(ManualError):
        await m.set_account(currency="EUR")  # old results are in dollars


async def test_a_market_ticket_goes_stale_and_a_waiting_one_does_not() -> None:
    class C(Clock):
        pass

    m, _ = await manual(clock=C)
    await m.place(buy())
    await m.place(buy(type=OrderType.LIMIT, price=Decimal(2395)))
    C.now = NOW + timedelta(minutes=16)
    assert [o.type for o in await m.orders()] == [OrderType.LIMIT]


async def test_the_price_reaching_the_stop_asks_the_user_and_the_close_is_booked() -> None:
    m, feed = await manual()
    tid = (await m.place(buy())).order_id or ""
    await m.done(tid, price=Decimal("2400"))
    push(feed, "2389.00", NOW + timedelta(seconds=5))
    await m.quote(GOLD)
    assert m.book.touched == {tid: "stop"} and len(await m.positions()) == 1  # asks, never assumes
    await m.closed(
        tid, Decimal("2389.50"), profit=Decimal("-106.20")
    )  # with the fees the user's platform shows
    assert await m.positions() == [] and m.book.balance == Decimal("893.80")
    out = [d for d in await m.history(NOW - timedelta(days=1), NOW + timedelta(days=1)) if d.reason]
    assert out[0].reason is CloseReason.STOP_LOSS and out[0].net == Decimal("-106.20")


async def test_change_and_close_are_requests_until_confirmed_and_never_pile_up() -> None:
    m, _ = await manual()
    tid = (await m.place(buy())).order_id or ""
    await m.done(tid, price=Decimal("2400"))
    await m.modify(tid, stop_loss=Decimal(2392))
    last = await m.modify(tid, stop_loss=Decimal(2394))
    assert len(m.book.tickets) == 1 and (await m.positions())[0].stop_loss == 2390
    await m.done(last.order_id or "")
    assert (await m.positions())[0].stop_loss == 2394
    c = await m.close(tid, Decimal("0.04"))
    with pytest.raises(ManualError):
        await m.done(c.order_id or "")  # a close needs the price
    await m.done(c.order_id or "", price=Decimal(2405))
    assert (await m.positions())[0].lots == Decimal("0.06") and m.book.balance == Decimal(1020)


async def test_the_book_survives_a_restart(tmp_path: Path) -> None:
    m, _ = await manual(tmp_path / "m.sqlite")
    tid = (await m.place(buy())).order_id or ""
    await m.done(tid, price=Decimal("2400"))
    waiting = await m.place(
        buy(type=OrderType.STOP, price=Decimal(2410), stop_loss=Decimal(2400), take_profit=None)
    )
    again, _ = await manual(tmp_path / "m.sqlite")
    assert [p.id for p in await again.positions()] == [tid]
    assert [o.id for o in await again.orders()] == [waiting.order_id]
