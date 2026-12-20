"""Deriv's public prices (T06), against a fake WebSocket."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.connectors import Capability
from app.connectors.deriv import DerivPrices
from app.connectors.errors import ConnectionLost, NotFound, PermissionDenied
from app.connectors.paper import LivePaperBroker, PaperConfig
from app.domain import AssetClass, OrderIntent, Side, Timeframe

NOW = datetime(2026, 12, 15, 12, 30, tzinfo=UTC)
ROWS = [
    ("frxXAUUSD", "commodities", 0.01), ("frxUSDJPY", "forex", 0.001), ("OTC_GDAXI", "indices", 0.01),
    ("cryBTCUSD", "cryptocurrency", 0.001), ("R_50", "synthetic_index", 0.0001),
]  # fmt: skip


class FakeSocket:
    def __init__(self) -> None:
        self.out: asyncio.Queue[str | None] = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []
        self.closed_market: set[str] = {"OTC_GDAXI"}

    def push(self, msg: dict[str, Any]) -> None:
        self.out.put_nowait(json.dumps(msg))

    async def send(self, raw: str) -> None:
        m = json.loads(raw)
        self.sent.append(m)
        rid = m.get("req_id")
        if "active_symbols" in m:
            self.push({"req_id": rid, "msg_type": "active_symbols", "active_symbols": [
                {"underlying_symbol": c, "market": k, "pip_size": p} for c, k, p in ROWS]})  # fmt: skip
        elif "ticks" in m:
            code = m["ticks"]
            if code in self.closed_market:
                self.push({"req_id": rid, "error": {"code": "MarketIsClosed", "message": "closed"}})
                return
            msg = self.tick(code, 2400.0) | {"req_id": rid}
            self.push(msg if m.get("subscribe") else {k: v for k, v in msg.items() if k != "subscription"})
        elif "ticks_history" in m:
            step, lo, hi = m["granularity"], int(m["start"]), int(m["end"])
            first = [{"epoch": lo, "open": 1, "high": 1, "low": 1, "close": 1}] if lo % step else []
            epochs = list(range(-(-lo // step) * step, hi + 1, step))[-m["count"] :]
            self.push({"req_id": rid, "msg_type": "candles", "candles": first + [
                {"epoch": e, "open": 10, "high": 12, "low": 9, "close": 11} for e in epochs]})  # fmt: skip

    def tick(self, code: str, price: float) -> dict[str, Any]:
        return {"msg_type": "tick", "subscription": {"id": code}, "tick": {
            "symbol": code, "bid": price, "ask": price + 0.2, "quote": price + 0.1, "epoch": int(NOW.timestamp())}}  # fmt: skip

    def __aiter__(self) -> FakeSocket:
        return self

    async def __anext__(self) -> str:
        m = await self.out.get()
        if m is None:
            raise StopAsyncIteration
        return m

    async def close(self) -> None:
        self.out.put_nowait(None)


async def connected() -> tuple[DerivPrices, FakeSocket]:
    sock = FakeSocket()

    async def dial(url: str) -> FakeSocket:
        return sock

    c = DerivPrices(dial=dial, now=lambda: NOW)
    await c.connect()
    return c, sock


async def test_markets_get_the_names_and_contracts_the_app_uses() -> None:
    c, _ = await connected()
    s = {x.symbol: x for x in await c.list_symbols()}
    assert s["XAUUSD"].contract_size == 100 and s["XAUUSD"].tick_value == 1  # 1 lot of gold: $1 per cent
    assert s["USDJPY"].tick_value_ccy == "JPY" and s["USDJPY"].digits == 3
    assert s["GER40"].quote == "EUR"
    assert s["BTCUSD"].asset_class is AssetClass.CRYPTO_CFD and s["BTCUSD"].is_24_7 and s["R_50"].is_24_7


async def test_candles_are_paged_aligned_and_marked_when_still_forming() -> None:
    c, sock = await connected()
    start = NOW - timedelta(days=20)
    bars = await c.get_bars("XAUUSD", Timeframe.M5, start, NOW + timedelta(minutes=1))
    assert len(bars) == 20 * 288 + 1  # more than one page of 5,000
    assert all(int(b.ts_open.timestamp()) % 300 == 0 for b in bars)
    assert bars[-1].ts_open == NOW and not bars[-1].complete and bars[-2].complete
    assert sum("ticks_history" in m for m in sock.sent) >= 2
    weeks = await c.get_bars("XAUUSD", Timeframe.W1, start, NOW)
    assert all(w.ts_open.weekday() == 0 for w in weeks) and not weeks[-1].complete


async def test_a_closed_market_shows_its_last_price_with_its_old_time() -> None:
    c, _ = await connected()
    assert (await c.quote("XAUUSD")).bid == 2400
    q = await c.quote("GER40")
    assert q.bid == 11 and q.ts <= NOW
    with pytest.raises(NotFound):
        await c.quote("NOPE")


async def test_it_can_only_read_prices() -> None:
    c, _ = await connected()
    assert Capability.TRADING not in c.capabilities
    for call in (
        c.account(),
        c.close("x"),
        c.place(OrderIntent(symbol="XAUUSD", side=Side.BUY, lots=Decimal(1))),
    ):
        with pytest.raises(PermissionDenied):
            await call  # type: ignore[misc]


async def test_the_stream_feeds_the_practice_account_and_restarts_after_a_drop() -> None:
    c, sock = await connected()
    paper = LivePaperBroker(c, await c.list_symbols(), PaperConfig(), stream=True)
    await paper.connect()
    paper.track("XAUUSD")
    assert [q.symbol for q in await paper.refresh()] == ["XAUUSD"]  # the first price is asked for
    await asyncio.sleep(0.02)
    asked = len(sock.sent)
    for p in (2401.0, 2402.0):
        sock.push(sock.tick("frxXAUUSD", p) | {"tick": sock.tick("frxXAUUSD", p)["tick"] | {
            "epoch": int(NOW.timestamp()) + int(p - 2400)}})  # fmt: skip
    c._now = lambda: NOW + timedelta(seconds=5)
    await asyncio.sleep(0.02)
    assert [q.bid for q in await paper.refresh()] == [2401, 2402]  # every change, in order
    assert len(sock.sent) == asked  # listened, not asked
    await c.disconnect()
    with pytest.raises(ConnectionLost):
        await c.quote("XAUUSD")
    await asyncio.sleep(0.02)
    assert paper._stream is not None and paper._stream.done()
    await paper.disconnect()
