"""Real-time feed: every tick between two reads is used, in order; the forming candle is display only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.api.events import EventBus
from app.api.feed import FeedStats, tick_data
from app.api.glue import bar_id
from app.connectors.mt5 import Mt5Connector, Mt5Settings
from app.connectors.paper import LivePaperBroker
from app.domain import OrderIntent, OrderType, Quote, Side, Timeframe
from tests.api.test_setup import TUESDAY, live_feed, price
from tests.connectors.fake_mt5 import NOW, FakeMt5, server_epoch
from tests.connectors.test_mt5_connector import make


def quote(symbol: str, bid: str, at: datetime, spread: str = "0.20") -> Quote:
    return Quote(symbol=symbol, ts=at, bid=Decimal(bid), ask=Decimal(bid) + Decimal(spread))


class TickStore:
    """A live connector that remembers every tick, like the MT5 terminal."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.ticks = inner, []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    async def ticks_since(self, symbol: str, after: Quote) -> list[Quote]:
        return [t for t in self.ticks if t.symbol == symbol and t.ts > after.ts]


async def test_a_spike_between_two_reads_still_hits_the_stop() -> None:
    live, specs = live_feed()
    price(live, "XAUUSD.m", "2400.00", TUESDAY)
    store = TickStore(live)
    paper = LivePaperBroker(store, specs)
    paper.track("XAUUSD.m")
    await paper.refresh()
    await paper.place(OrderIntent(client_order_id="c1", symbol="XAUUSD.m", side=Side.BUY, type=OrderType.MARKET,
                                  lots=Decimal("0.10"), stop_loss=Decimal("2390.00")))  # fmt: skip
    ms = timedelta(milliseconds=1)
    store.ticks = [
        quote("XAUUSD.m", p, TUESDAY + i * 20 * ms) for i, p in ((1, "2399"), (2, "2388"), (3, "2400"))
    ]
    got = await paper.refresh()
    assert [q.bid for q in got] == [Decimal("2399"), Decimal("2388"), Decimal("2400")]
    assert await paper.positions() == []  # the last price alone (2400) would have missed it
    assert await paper.refresh() == []


async def test_ticks_of_two_markets_are_applied_in_time_order() -> None:
    live, specs = live_feed()
    for s, p in (("XAUUSD.m", "2400.00"), ("EURUSD.m", "1.10000")):
        price(live, s, p, TUESDAY)
    store = TickStore(live)
    paper = LivePaperBroker(store, specs)
    paper.track("XAUUSD.m", "EURUSD.m")
    await paper.refresh()
    s = timedelta(seconds=1)
    store.ticks = [quote("EURUSD.m", "1.10010", TUESDAY + 2 * s, "0.00010"), quote("XAUUSD.m", "2401", TUESDAY + s),
                   quote("XAUUSD.m", "2402", TUESDAY + 3 * s)]  # fmt: skip
    assert [q.symbol for q in await paper.refresh()] == ["XAUUSD.m", "EURUSD.m", "XAUUSD.m"]


async def test_a_burst_is_saved_once_and_a_closed_trade_at_once() -> None:
    live, specs = live_feed()
    price(live, "XAUUSD.m", "2400.00", TUESDAY)
    saves: list[str] = []

    class Store:
        def load(self) -> None:
            return None

        def save(self, data: str) -> None:
            saves.append(data)

    feed = TickStore(live)
    paper = LivePaperBroker(feed, specs, store=Store())  # type: ignore[arg-type]
    paper.track("XAUUSD.m")
    await paper.refresh()
    await paper.place(OrderIntent(client_order_id="c1", symbol="XAUUSD.m", side=Side.BUY, type=OrderType.MARKET,
                                  lots=Decimal("0.10"), stop_loss=Decimal("2390.00")))  # fmt: skip
    ms = timedelta(milliseconds=1)
    feed.ticks = [quote("XAUUSD.m", "2399", TUESDAY + ms)]
    await paper.refresh()
    n = len(saves)
    feed.ticks = [quote("XAUUSD.m", "2398", TUESDAY + i * ms) for i in range(2, 50)]
    await paper.refresh()
    assert len(saves) == n  # only the price moved, less than a second later
    feed.ticks = [quote("XAUUSD.m", "2380", TUESDAY + 60 * ms)]
    await paper.refresh()
    assert len(saves) == n + 1 and await paper.positions() == []


async def test_mt5_returns_every_recorded_tick_with_broker_times() -> None:
    fake = FakeMt5()
    conn = make(fake)
    await conn.connect()
    try:
        base = server_epoch(NOW) * 1000
        rows = [
            (base - 900, 1.1000, 1.1001),
            (base - 400, 1.1005, 1.1006),
            (base - 300, 0.0, 1.1),
            (base, 1.1002, 1.1003),
        ]
        fake.ticks = {"EURUSD": [{"time_msc": t, "bid": b, "ask": a} for t, b, a in rows]}  # type: ignore[attr-defined]
        fake.prices["EURUSD"] = (1.1002, 1.1003)
        after = quote("EURUSD", "1.1000", NOW - timedelta(milliseconds=900), "0.0001")
        got = await conn.ticks_since("EURUSD", after)
        assert [(q.ts, q.bid) for q in got] == [(NOW - timedelta(milliseconds=400), Decimal("1.10050")),
                                                (NOW, Decimal("1.10020"))]  # fmt: skip
        assert await conn.ticks_since("EURUSD", got[-1]) == []
        fake.ticks = {}  # type: ignore[attr-defined]  # tick store lagging: the current price still arrives
        assert [q.ts for q in await conn.ticks_since("EURUSD", after)] == [NOW]
        asleep = after.model_copy(update={"ts": NOW - timedelta(hours=1)})
        assert [q.ts for q in await conn.ticks_since("EURUSD", asleep)] == [NOW]
    finally:
        await conn.disconnect()


async def test_mt5_forming_candle_is_marked_and_never_in_the_closed_bars() -> None:
    fake = FakeMt5()
    conn = make(fake)
    await conn.connect()
    try:
        row = {"time": server_epoch(NOW - timedelta(minutes=10)), "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.1,
               "tick_volume": 5, "real_volume": 0, "spread": 1}  # fmt: skip
        from app.connectors.mt5 import mapping as m

        fake.rates[("EURUSD", m.TIMEFRAMES[Timeframe.M15])] = [row]
        bar = await conn.forming_bar("EURUSD", Timeframe.M15)
        assert bar is not None and not bar.complete
        assert await conn.get_bars("EURUSD", Timeframe.M15, NOW - timedelta(hours=1), NOW) == []
        fake.rates[("EURUSD", m.TIMEFRAMES[Timeframe.M5])] = [row]  # finished at 09:55: not forming any more
        assert await conn.forming_bar("EURUSD", Timeframe.M5) is None
    finally:
        await conn.disconnect()


def test_the_last_price_of_a_burst_reaches_the_screen() -> None:
    now = [0.0]
    bus = EventBus(clock=lambda: now[0])
    q = bus.subscribe()
    for i in range(5):
        bus.publish_tick("XAUUSD", {"bid": str(i)})
    now[0] = 0.3
    bus.flush_ticks()
    bus.flush_ticks()
    assert [q.get_nowait()["data"]["bid"] for _ in range(q.qsize())] == ["0", "4"]


def test_feed_stats_and_candle_change() -> None:
    at = datetime(2026, 12, 8, 10, 0, 0, tzinfo=UTC)
    st = FeedStats()
    for i in range(3):
        st.add(quote("XAUUSD", "2400", at + timedelta(milliseconds=200 * i)))
    st.read_done(0.004)
    snap = st.snapshot(at + timedelta(seconds=1))
    assert snap["read_ms"] == 4.0 and snap["markets"][0]["age_s"] == 0.6
    assert snap["markets"][0]["ticks_last_minute"] == 3
    assert tick_data(quote("XAUUSD", "2400", at))["ts"] == at.isoformat()
    s = timedelta(seconds=1)
    assert bar_id(at + s, Timeframe.H1) == bar_id(at - s, Timeframe.H1) != bar_id(at + 3 * s, Timeframe.H1)


async def test_an_old_weekend_price_is_never_mistaken_for_a_time_zone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.connectors.mt5.connector.CLOCK_WAIT_S", 0)
    for age in (timedelta(hours=40), timedelta(hours=3)):  # exact half hours, so each looks like an offset
        fake = FakeMt5()
        real_now = fake.now + age
        conn = Mt5Connector(Mt5Settings(), api=fake, now=lambda now=real_now: now)  # type: ignore[misc]
        await conn.connect()
        try:
            assert conn.clock.mode == "ny_close" and not conn.clock.verified
            assert real_now - (await conn.quote("EURUSD")).ts == age  # shown as old, not as live
        finally:
            await conn.disconnect()


async def test_an_unusual_broker_time_zone_is_accepted_when_prices_move(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.connectors.mt5.connector.CLOCK_WAIT_S", 0)
    fake = FakeMt5()
    started = fake.now
    reads = [0]
    tick = fake.symbol_info_tick

    def moving(name: str) -> Any:
        reads[0] += 1
        fake.now = started + timedelta(seconds=reads[0])
        return tick(name)

    fake.symbol_info_tick = moving  # type: ignore[method-assign]
    conn = Mt5Connector(
        Mt5Settings(), api=fake, now=lambda: fake.now + timedelta(hours=2)
    )  # a broker on plain GMT
    await conn.connect()
    try:
        assert conn.clock.fixed_offset == timedelta(0) and conn.clock.verified
    finally:
        await conn.disconnect()
