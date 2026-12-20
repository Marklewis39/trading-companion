from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.data import EventBus, SpreadTracker, SymbolRegistry
from tests.factories import btcusdt, eurusd, xauusd


def test_spread_tracker_rolls_and_flags_wide_spreads() -> None:
    t = SpreadTracker(window=100)
    for i in range(150):
        t.add("EURUSD", Decimal("0.0001") if i % 10 else Decimal("0.0005"))
    assert t.count("EURUSD") == 100
    assert t.median("EURUSD") == Decimal("0.0001")
    assert t.percentile("EURUSD", 95) == Decimal("0.0005")
    assert t.is_wide("EURUSD", Decimal("0.0003"))
    assert not t.is_wide("EURUSD", Decimal("0.00015"))
    assert not t.is_wide("GBPUSD", Decimal("1"))  # no data yet: never block on a guess


async def test_bus_isolates_failing_handlers() -> None:
    bus = EventBus()
    got: list[int] = []

    def broken(_: int) -> None:
        raise RuntimeError("boom")

    async def good(x: int) -> None:
        got.append(x)

    bus.subscribe(int, broken)
    off = bus.subscribe(int, good)
    await bus.publish(1)
    off()
    await bus.publish(2)
    assert got == [1] and len(bus.errors) == 2


def test_registry_maps_names_and_refreshes_daily() -> None:
    now = [datetime(2025, 3, 12, tzinfo=UTC)]
    reg = SymbolRegistry(now=lambda: now[0])
    reg.add("mt5:hfm", [xauusd(symbol="XAUUSD.m"), eurusd(symbol="EURUSDm")])
    reg.add("ccxt:binance", [btcusdt()])
    assert [listing.broker_symbol for listing in reg.listings("XAUUSD")] == ["XAUUSD.m"]
    assert reg.spec("mt5:hfm", "EURUSD") is not None  # canonical name works too
    assert reg.search("xau")[0].broker_symbol == "XAUUSD.m"
    assert not reg.needs_refresh("mt5:hfm")
    now[0] += timedelta(days=1)
    assert reg.needs_refresh("mt5:hfm") and reg.needs_refresh("never-seen")
