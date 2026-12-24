"""cTrader (T06) against a fake Open API server: the shared connector tests and the safety rules."""

from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.connectors import Connector
from app.connectors.ctrader import CTraderConnector, CTraderSettings
from app.connectors.ctrader.connector import overnight
from app.connectors.errors import AuthFailed, ConnectionLost
from app.domain import AssetClass, CloseReason, ErrorCode, OrderIntent, Side, SwapMode, Timeframe
from tests.connectors.conformance import ConnectorConformance

NOW = datetime(2026, 12, 15, 12, 30, tzinfo=UTC)
MS = int(NOW.timestamp() * 1000)
ACC = 777


class FakeCTrader:
    """One server that survives reconnects; every ``dial`` is a new line to it."""

    def __init__(self) -> None:
        self.bid, self.ask = 1.10000, 1.10010
        self.scope, self.token, self.real = 1, "good", False
        self.positions: dict[int, dict[str, Any]] = {}
        self.orders: dict[int, dict[str, Any]] = {}
        self.done: dict[int, dict[str, Any]] = {}
        self.deals: list[dict[str, Any]] = []
        self.ids = itertools.count(1)
        self.sent: list[dict[str, Any]] = []
        self.urls: list[str] = []
        self.balance = 1_000_000  # 10,000.00
        self.lose_fill = False
        self.error: str | None = None
        self.out: asyncio.Queue[str | None] = asyncio.Queue()

    async def dial(self, url: str) -> FakeCTrader:
        self.urls.append(url)
        self.out = asyncio.Queue()
        return self

    def push(self, kind: int, payload: dict[str, Any], mid: Any = None) -> None:
        self.out.put_nowait(
            json.dumps({"payloadType": kind, "payload": payload} | ({"clientMsgId": mid} if mid else {}))
        )

    def spot(self, **p: float) -> None:
        self.push(2131, {"symbolId": 1, "timestamp": MS} | {k: round(v * 100_000) for k, v in p.items()})

    async def send(self, raw: str) -> None:
        m = json.loads(raw)
        self.sent.append(m)
        kind, p, mid = m["payloadType"], m["payload"], m.get("clientMsgId")
        if kind == 51:
            return
        if kind > 2102 and kind not in (2149, 2173):
            assert p["ctidTraderAccountId"] == ACC
        if kind in (2106, 2108, 2110, 2111):
            self.trade(kind, p, mid)
            return
        ok, answer = self.answer(kind, p)
        self.push(kind + 1 if ok else 2142, answer, mid)
        if kind == 2127:
            self.spot(bid=self.bid, ask=self.ask)

    def answer(self, kind: int, p: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        if kind == 2149:
            if p["accessToken"] != self.token:
                return False, {"errorCode": "CH_ACCESS_TOKEN_INVALID", "description": "Invalid access token"}
            return True, {"permissionScope": self.scope, "ctidTraderAccount": [
                {"ctidTraderAccountId": ACC, "isLive": self.real, "traderLogin": 5}]}  # fmt: skip
        if kind == 2173:
            self.token = "fresh"
            return True, {"accessToken": "fresh", "refreshToken": "r2", "tokenType": "bearer", "expiresIn": 1}
        if kind == 2112:
            return True, {
                "asset": [{"assetId": i, "name": n} for i, n in enumerate(("EUR", "USD", "XAU", "US500"), 1)]
            }
        if kind == 2121:
            return True, {
                "trader": {
                    "balance": self.balance,
                    "depositAssetId": 2,
                    "leverageInCents": 10000,
                    "moneyDigits": 2,
                }
            }
        if kind == 2114:
            return True, {"symbol": [
                {"symbolId": 1, "symbolName": "EURUSD", "baseAssetId": 1, "quoteAssetId": 2, "enabled": True},
                {"symbolId": 2, "symbolName": "XAUUSD", "baseAssetId": 3, "quoteAssetId": 2, "enabled": True},
                {"symbolId": 3, "symbolName": "OLD", "enabled": False}]}  # fmt: skip
        if kind == 2116:
            full = {1: {"symbolId": 1, "digits": 5, "lotSize": 10_000_000, "minVolume": 100_000, "stepVolume": 100_000,
                        "maxVolume": 1_000_000_000},
                    2: {"symbolId": 2, "digits": 2, "lotSize": 10_000, "minVolume": 100, "stepVolume": 100,
                        "maxVolume": 1_000_000}}  # fmt: skip
            return True, {"symbol": [full[i] for i in p["symbolId"]]}
        if kind == 2124:
            return True, {"position": list(self.positions.values()), "order": list(self.orders.values())}
        if kind == 2187:
            return True, {"moneyDigits": 2, "positionUnrealizedPnL": [
                {"positionId": i, "grossUnrealizedPnL": -100, "netUnrealizedPnL": -150} for i in self.positions]}  # fmt: skip
        if kind == 2133:
            assert p["toTimestamp"] - p["fromTimestamp"] <= 7 * 86_400_000
            return True, {"hasMore": False, "deal": [
                d for d in self.deals if p["fromTimestamp"] <= d["executionTimestamp"] <= p["toTimestamp"]]}  # fmt: skip
        if kind == 2181:
            return True, {"order": self.done[p["orderId"]]}
        if kind == 2137:
            rows = range(p["toTimestamp"] // 3_600_000, p["fromTimestamp"] // 3_600_000 - 1, -1)
            bars = [{"utcTimestampInMinutes": h * 60, "low": 110_000, "deltaOpen": 10, "deltaHigh": 50, "deltaClose": 20,
                     "volume": 3} for h in rows if h * 3_600_000 >= p["fromTimestamp"]]  # fmt: skip
            return True, {"trendbar": bars[:50], "hasMore": len(bars) > 50}  # the newest 50
        return True, {}

    def trade(self, kind: int, p: dict[str, Any], mid: str) -> None:
        if self.error:
            self.push(2132, {"errorCode": self.error, "description": "no"}, mid)
            return
        if kind == 2108:
            o = self.orders.pop(p["orderId"])
            self.push(2126, {"executionType": 5, "order": o}, mid)
        elif kind == 2110:
            pos = self.positions[p["positionId"]]
            for k in ("stopLoss", "takeProfit"):
                pos.pop(k, None)
                if k in p:
                    pos[k] = p[k]
            self.push(2126, {"executionType": 4, "position": pos}, mid)
        elif kind == 2111:
            pos = self.positions[p["positionId"]]
            self.exit(pos, p["volume"], {"orderType": 1}, mid)
        else:
            self.open(p, mid)

    def open(self, p: dict[str, Any], mid: str) -> None:
        oid = next(self.ids)
        data = {"symbolId": p["symbolId"], "volume": p["volume"], "tradeSide": p["tradeSide"], "label": p["label"],
                "openTimestamp": MS}  # fmt: skip
        order = {"orderId": oid, "tradeData": data, "orderType": p["orderType"]}
        if p["orderType"] != 1:
            self.orders[oid] = order | {
                k: p[k] for k in ("limitPrice", "stopPrice", "stopLoss", "takeProfit") if k in p
            }
            self.push(2126, {"executionType": 2, "order": order}, mid)
            return
        assert "stopLoss" not in p  # the real server refuses exact levels on market orders
        assert all(p[k] % 1 == 0 for k in ("relativeStopLoss", "relativeTakeProfit") if k in p)
        buy = p["tradeSide"] == 1
        price, sign = (self.ask, 1) if buy else (self.bid, -1)
        pid = next(self.ids)
        pos = {"positionId": pid, "tradeData": data, "positionStatus": 1, "price": price, "moneyDigits": 2, "swap": 0,
               "commission": -30, "usedMargin": 1100}  # fmt: skip
        if "relativeStopLoss" in p:
            pos["stopLoss"] = round(price - sign * p["relativeStopLoss"] / 100_000, 5)
        self.positions[pid] = pos
        deal = self.deal(pid, oid, p["volume"], p["tradeSide"], price)
        self.push(2126, {"executionType": 2, "order": order}, mid)
        if not self.lose_fill:
            self.push(2126, {"executionType": 3, "order": order, "position": pos, "deal": deal}, mid)

    def deal(self, pid: int, oid: int, volume: int, side: int, price: float, **more: Any) -> dict[str, Any]:
        d = {"dealId": next(self.ids), "orderId": oid, "positionId": pid, "filledVolume": volume, "symbolId": 1,
             "executionTimestamp": MS, "tradeSide": side, "dealStatus": 2, "executionPrice": price, "commission": -30,
             "moneyDigits": 2} | more  # fmt: skip
        self.deals.append(d)
        return d

    def exit(self, pos: dict[str, Any], volume: int, order: dict[str, Any], mid: str | None = None) -> None:
        data, oid = pos["tradeData"], next(self.ids)
        self.done[oid] = {"orderId": oid} | order
        price = order.get("executionPrice", self.bid if data["tradeSide"] == 1 else self.ask)
        deal = self.deal(pos["positionId"], oid, volume, 3 - data["tradeSide"], price, closePositionDetail={
            "entryPrice": pos["price"], "grossProfit": -500, "swap": -10, "commission": -60, "balance": 0, "moneyDigits": 2})  # fmt: skip
        data["volume"] -= volume
        if data["volume"] == 0:
            del self.positions[pos["positionId"]]
        self.push(2126, {"executionType": 3, "deal": deal, "position": pos}, mid)

    def __aiter__(self) -> FakeCTrader:
        return self

    async def __anext__(self) -> str:
        m = await self.out.get()
        if m is None:
            raise StopAsyncIteration
        return m

    async def close(self) -> None:
        self.out.put_nowait(None)


def make(fake: FakeCTrader, **kw: Any) -> CTraderConnector:
    keys = {"client_id": "id", "client_secret": "secret", "access_token": "good"}
    return CTraderConnector(kw.pop("settings", None), **(keys | kw), dial=fake.dial, now=lambda: NOW)


@pytest.fixture
async def line() -> AsyncIterator[tuple[CTraderConnector, FakeCTrader]]:
    fake = FakeCTrader()
    c = make(fake)
    await c.connect()
    yield c, fake
    await c.disconnect()


def buy(**kw: Any) -> OrderIntent:
    base = {"symbol": "EURUSD", "side": Side.BUY, "lots": Decimal("0.10"), "stop_loss": Decimal("1.09500")}
    return OrderIntent(**(base | kw))


class TestCTraderConformance(ConnectorConformance):
    symbol = "EURUSD"

    @pytest.fixture
    async def connector(self, line: tuple[CTraderConnector, FakeCTrader]) -> Connector:
        return line[0]


async def test_markets_lots_and_money_are_translated(line: tuple[CTraderConnector, FakeCTrader]) -> None:
    c, fake = line
    eur, gold = await c.list_symbols()
    assert eur.contract_size == 100_000 and eur.lot_min == Decimal("0.01") and eur.tick_value == 1
    assert gold.contract_size == 100 and gold.asset_class is AssetClass.METAL and gold.tick_value == 1
    assert fake.urls == ["wss://demo.ctraderapi.com:5036"]
    await c.place(buy())
    order = next(m["payload"] for m in fake.sent if m["payloadType"] == 2106)
    assert order["volume"] == 1_000_000  # 0.10 lot = 10,000 euros, in hundredths
    assert order["relativeStopLoss"] == 510  # from the ask
    (p,) = await c.positions()
    assert p.stop_loss == Decimal("1.09500") and p.commission == Decimal("-0.30")  # then set exactly
    a = await c.account()
    assert a.balance == 10_000 and a.equity == Decimal("9998.5") and a.margin_used == 11


@pytest.mark.parametrize(
    ("extra", "want"),
    [
        ({"swapCalculationType": 0}, (SwapMode.POINTS, Decimal("-7.5"), 2)),  # -0.75 pips
        ({"swapCalculationType": "POINTS"}, (SwapMode.POINTS, Decimal("-0.75"), 2)),
        ({"swapPeriod": 8}, (SwapMode.POINTS, Decimal("-22.5"), 2)),  # three times a day
        ({"swapRollover3Days": "FRIDAY"}, (SwapMode.POINTS, Decimal("-7.5"), 4)),
    ],
)
def test_overnight_fees_become_points(extra: dict[str, Any], want: tuple[SwapMode, Decimal, int]) -> None:
    got = overnight(
        {"swapLong": -0.75, "swapShort": 0.2, "pipPosition": 4, "swapRollover3Days": 3} | extra, 5, "EURUSD"
    )
    assert (got["swap_mode"], got["swap_long"], got["swap_triple_weekday"]) == want


def test_a_yearly_percentage_fee_is_logged_not_guessed(caplog: pytest.LogCaptureFixture) -> None:
    assert overnight({"swapLong": -5, "swapCalculationType": 1, "pipPosition": 2}, 2, "US500") == {}
    assert "US500" in caplog.text and overnight({}, 5, "EURUSD") == {}


async def test_only_the_changed_side_of_a_price_is_sent(line: tuple[CTraderConnector, FakeCTrader]) -> None:
    c, fake = line
    stream = c.stream_quotes(["EURUSD"])
    first = await anext(stream)
    fake.spot(ask=1.10020)
    second = await anext(stream)
    assert (first.bid, second.bid, second.ask) == (Decimal("1.10000"), Decimal("1.10000"), Decimal("1.10020"))
    await fake.close()
    with pytest.raises(ConnectionLost):
        await anext(stream)
    assert not c.connected
    await stream.aclose()


async def test_long_candle_requests_are_joined(line: tuple[CTraderConnector, FakeCTrader]) -> None:
    c, _ = line
    bars = await c.get_bars("EURUSD", Timeframe.H1, NOW - timedelta(hours=120), NOW)
    assert len(bars) == 120 and bars[-1].ts_open == NOW.replace(minute=0) and not bars[-1].complete
    assert all(b.ts_open - a.ts_open == timedelta(hours=1) for a, b in itertools.pairwise(bars))
    b = bars[0]
    assert (b.open, b.high, b.low, b.close) == tuple(
        map(Decimal, ("1.10010", "1.10050", "1.10000", "1.10020"))
    )


async def test_an_order_without_an_answer_is_never_sent_twice(
    line: tuple[CTraderConnector, FakeCTrader], monkeypatch: pytest.MonkeyPatch
) -> None:
    c, fake = line
    real = asyncio.wait_for
    monkeypatch.setattr(
        "app.connectors.ctrader.connector.asyncio.wait_for", lambda f, t: real(f, min(t, 0.05))
    )
    fake.lose_fill = True
    intent = buy()
    with pytest.raises(ConnectionLost):
        await c.place(intent)
    fresh = make(fake)  # after a restart
    await fresh.connect()
    ack = await fresh.place(intent)
    assert ack.ok and ack.duplicate and len(fake.positions) == 1
    await fresh.disconnect()


async def test_refusals_are_explained(line: tuple[CTraderConnector, FakeCTrader]) -> None:
    c, fake = line
    fake.error = "NOT_ENOUGH_MONEY"
    assert (await c.place(buy())).error is ErrorCode.INSUFFICIENT_MARGIN
    fake.error = "MARKET_CLOSED"
    assert (await c.place(buy())).error is ErrorCode.MARKET_CLOSED
    assert (await c.place(buy(stop_loss=None))).error is ErrorCode.INVALID_STOPS


async def test_history_says_what_closed_the_trade(line: tuple[CTraderConnector, FakeCTrader]) -> None:
    c, fake = line
    for more, reason in (({"orderType": 4, "executionPrice": 1.095, "stopPrice": 1.095, "limitPrice": 1.11}, CloseReason.STOP_LOSS),
                         ({"orderType": 4, "executionPrice": 1.11, "stopPrice": 1.095, "limitPrice": 1.11}, CloseReason.TAKE_PROFIT),
                         ({"orderType": 1, "isStopOut": True}, CloseReason.STOP_OUT)):  # fmt: skip
        ack = await c.place(buy())
        pos = fake.positions[int(str(ack.position_id))]
        fake.exit(pos, pos["tradeData"]["volume"], more)
        out = [d for d in await c.history(NOW - timedelta(days=20), NOW) if d.position_id == ack.position_id]
        assert out[-1].reason is reason and out[-1].profit == -5 and out[-1].commission == Decimal("-0.6")


async def test_a_real_account_or_a_view_only_token_cannot_trade() -> None:
    fake = FakeCTrader()
    fake.real = True
    c = make(fake, settings=CTraderSettings(demo=False))
    await c.connect()
    assert fake.urls == ["wss://live.ctraderapi.com:5036"] and not (await c.account()).trade_allowed
    assert "read-only" in str((await c.place(buy())).message)
    await c.disconnect()
    with pytest.raises(AuthFailed, match="no demo account"):
        await make(fake).connect()
    fake.real, fake.scope = False, 0
    c = make(fake)
    await c.connect()
    assert (await c.place(buy())).error is ErrorCode.PERMISSION_DENIED
    await c.disconnect()
    assert not any(m["payloadType"] == 2106 for m in fake.sent)


async def test_an_expired_token_is_renewed_once_and_saved() -> None:
    fake, saved = FakeCTrader(), []
    c = make(fake, access_token="old", refresh_token="r1", on_tokens=lambda a, r: saved.append((a, r)))
    await c.connect()
    assert c.connected and saved == [("fresh", "r2")]
    await c.disconnect()
    with pytest.raises(AuthFailed, match="Invalid access token"):
        await make(fake, access_token="old").connect()
