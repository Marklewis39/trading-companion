"""Alpaca (T06) against a fake of its REST service: the shared connector tests and the safety rules."""

from __future__ import annotations

import itertools
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.connectors import Capability, Connector
from app.connectors.alpaca import AlpacaConnector, AlpacaSettings
from app.connectors.errors import AuthFailed, ConnectionLost, PermissionDenied
from app.domain import CloseReason, DealKind, ErrorCode, OrderIntent, OrderStatus, OrderType, Side, Timeframe
from tests.connectors.conformance import ConnectorConformance

NOW = datetime(2026, 12, 15, 16, 0, tzinfo=UTC)


class FakeAlpaca:
    """Enough of Alpaca's behaviour: bracket legs are held until the parent fills and hold the shares afterwards."""

    def __init__(self) -> None:
        self.bid, self.ask, self.cash = 200.00, 200.02, 100_000.0
        self.book: dict[str, dict[str, Any]] = {}
        self.held: dict[str, dict[str, Any]] = {}
        self.fills: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str]] = []
        self.ids = itertools.count(1)
        self.open = True
        self.lose_answer = False
        self.refuse_close = 0

    async def __call__(self, method: str, url: str, query: dict[str, str], body: Any) -> tuple[int, Any]:
        host, path = re.fullmatch(r"(https://[^/]+)(/.*)", url).groups()  # type: ignore[union-attr]
        self.calls.append((method, url))
        assert host == (
            "https://data.alpaca.markets" if "/stocks/" in path else "https://paper-api.alpaca.markets"
        )
        last = path.rsplit("/", 1)[1]
        if path == "/v2/account":
            worth = sum((self.bid - p["avg"]) * p["qty"] for p in self.held.values())
            return 200, {"account_number": "PA1", "currency": "USD", "cash": str(self.cash), "multiplier": "2",
                         "equity": str(round(self.cash + worth, 2)), "initial_margin": "0"}  # fmt: skip
        if path == "/v2/clock":
            return 200, {"is_open": self.open}
        if path == "/v2/assets":
            good = {"tradable": True, "easy_to_borrow": True, "marginable": True, "exchange": "NASDAQ"}
            return 200, [good | {"symbol": "AAPL"}, good | {"symbol": "BRK.B", "exchange": "NYSE"},
                         good | {"symbol": "PENNY", "exchange": "OTC"}, good | {"symbol": "HARD", "easy_to_borrow": False}]  # fmt: skip
        if path == "/v2/stocks/quotes/latest":
            q = {"t": NOW.isoformat().replace("+00:00", ".123456789Z"), "bp": self.bid, "ap": self.ask}
            return 200, {"quotes": {s: q for s in query["symbols"].split(",")}}
        if path == "/v2/stocks/bars":
            t = NOW.replace(minute=0)
            rows = [{"t": (t - timedelta(hours=h)).isoformat(), "o": 199, "h": 201, "l": 198, "c": 200, "v": 5, "n": 2}
                    for h in (2, 1, 0)]  # fmt: skip
            first = "page_token" not in query
            return 200, {"bars": {query["symbols"]: rows[:2] if first else rows[2:]}, "next_page_token": "p2" if first else None}  # fmt: skip
        if path == "/v2/positions":
            return 200, [{"symbol": s, "asset_class": "us_equity", "side": "long" if p["qty"] > 0 else "short",
                          "qty": str(p["qty"]), "avg_entry_price": str(p["avg"]),
                          "unrealized_pl": str(round((self.bid - p["avg"]) * p["qty"], 2))} for s, p in self.held.items()]  # fmt: skip
        if path.startswith("/v2/positions/"):
            return self.flatten(last)
        if path == "/v2/orders:by_client_order_id":
            hit = next(
                (o for o in self.book.values() if o["client_order_id"] == query["client_order_id"]), None
            )
            return (200, hit) if hit else (404, {"message": "order not found"})
        if path == "/v2/account/activities/FILL":
            return 200, self.fills if "page_token" not in query else []
        if path == "/v2/orders":
            return self.submit(body) if method == "POST" else (200, self.listing(query))
        o = self.book[last]
        if method == "PATCH":
            o |= body
        if method == "DELETE":
            self.kill(o)
            return 204, None
        return 200, o

    def listing(self, query: dict[str, str]) -> list[dict[str, Any]]:
        want = {
            "open": ("new", "held"),
            "closed": ("filled", "canceled"),
            "all": ("new", "held", "filled", "canceled"),
        }
        rows = [o for o in self.book.values() if o["status"] in want[query["status"]]]
        if query["nested"] == "true":
            rows = [o for o in rows if not o.get("leg_of")]
        return rows[::-1]

    def add(self, **o: Any) -> dict[str, Any]:
        oid = f"id-{next(self.ids)}"
        self.book[oid] = {
            "id": oid,
            "client_order_id": f"auto-{oid}",
            "created_at": NOW.isoformat(),
            "legs": [],
        } | o
        return self.book[oid]

    def submit(self, b: dict[str, Any]) -> tuple[int, Any]:
        if any(o["client_order_id"] == b.get("client_order_id") for o in self.book.values()):
            return 422, {"message": "client_order_id must be unique"}
        if int(b["qty"]) > 900:
            return 403, {"message": "insufficient buying power"}
        legs = [x for x in (b.pop("stop_loss", None), b.pop("take_profit", None)) if x]
        o = self.add(status="new", **b)
        out = "sell" if b["side"] == "buy" else "buy"
        o["legs"] = [self.add(symbol=b["symbol"], qty=b["qty"], side=out, status="held", leg_of=o["id"],
                              type="stop" if "stop_price" in x else "limit", **x) for x in legs]  # fmt: skip
        if b["type"] == "market":
            self.fill(o, self.ask if b["side"] == "buy" else self.bid)
        if self.lose_answer:
            self.lose_answer = False
            raise ConnectionLost("the answer got lost")
        return 200, o

    def fill(self, o: dict[str, Any], price: float) -> None:
        o |= {"status": "filled", "filled_avg_price": str(price), "filled_at": NOW.isoformat()}
        n = int(o["qty"]) * (1 if o["side"] == "buy" else -1)
        self.fills.append({"id": f"f{len(self.fills):03}", "symbol": o["symbol"], "qty": o["qty"], "price": str(price),
                           "side": o["side"], "order_id": o["id"], "transaction_time": NOW.isoformat()})  # fmt: skip
        p = self.held.pop(o["symbol"], None)
        if p is None:
            self.held[o["symbol"]] = {"qty": n, "avg": price}
        else:
            self.cash += (price - p["avg"]) * p["qty"]
        for leg in o["legs"]:
            leg["status"] = "new"

    def kill(self, o: dict[str, Any]) -> None:
        for x in [
            o,
            *o["legs"],
            *(y for y in self.book.values() if y.get("leg_of") == o.get("leg_of") is not None),
        ]:
            if x["status"] in ("new", "held"):
                x["status"] = "canceled"

    def flatten(self, symbol: str) -> tuple[int, Any]:
        if symbol not in self.held:
            return 404, {"message": "position does not exist"}
        if self.refuse_close or any(o["status"] == "new" for o in self.book.values()):
            self.refuse_close -= 1
            return 403, {"message": "insufficient qty available for order"}
        n = self.held[symbol]["qty"]
        o = self.add(
            symbol=symbol, qty=str(abs(n)), side="sell" if n > 0 else "buy", type="market", status="new"
        )
        self.fill(o, self.bid if n > 0 else self.ask)
        return 200, o


async def _nosleep(_: float) -> None:
    return None


async def connected(fake: FakeAlpaca, **settings: Any) -> AlpacaConnector:
    c = AlpacaConnector(AlpacaSettings(**settings), send=fake, now=lambda: NOW, sleep=_nosleep)
    await c.connect()
    return c


def buy(**kw: Any) -> OrderIntent:
    base = {"symbol": "AAPL", "side": Side.BUY, "lots": Decimal(10), "stop_loss": Decimal("198")}
    return OrderIntent(**(base | kw))


class TestAlpacaConformance(ConnectorConformance):
    symbol = "AAPL"

    @pytest.fixture
    async def connector(self) -> AsyncIterator[Connector]:
        yield await connected(FakeAlpaca())


async def test_only_shares_that_trade_both_ways_are_listed() -> None:
    c = await connected(FakeAlpaca())
    assert [s.symbol for s in await c.list_symbols()] == ["AAPL", "BRK.B"]
    assert Capability.PARTIAL_CLOSE not in c.capabilities


async def test_it_can_never_reach_transfers_or_settings() -> None:
    fake = FakeAlpaca()
    c = await connected(fake)
    n = len(fake.calls)
    for method, path in (("POST", "/v2/wallets/transfers"), ("GET", "/v2/wallets"), ("PATCH", "/v2/account/configurations"),
                         ("DELETE", "/v2/orders"), ("DELETE", "/v2/positions"), ("POST", "/v2/orders/../wallets/transfers"),
                         ("GET", "/v2/account/../wallets")):  # fmt: skip
        with pytest.raises(PermissionDenied):
            await c._raw(method, path)
    assert len(fake.calls) == n


async def test_a_lost_answer_is_found_again_also_after_a_restart() -> None:
    fake = FakeAlpaca()
    c = await connected(fake)
    intent = buy()
    fake.lose_answer = True
    with pytest.raises(ConnectionLost):
        await c.place(intent)
    again = await connected(fake)  # a new start: nothing remembered
    ack = await again.place(intent)
    assert ack.ok and ack.duplicate and ack.position_id == "AAPL"
    (p,) = await again.positions()
    assert p.lots == 10 and p.client_order_id == intent.client_order_id and p.origin == "app"
    assert p.stop_loss == Decimal("198")


async def test_a_second_trade_on_the_same_share_is_refused() -> None:
    c = await connected(FakeAlpaca())
    assert (await c.place(buy())).ok
    ack = await c.place(buy())
    assert ack.error is ErrorCode.INVALID_ORDER and "already an open AAPL" in str(ack.message)


async def test_closed_market_and_missing_money_are_said_plainly() -> None:
    fake = FakeAlpaca()
    c = await connected(fake)
    assert (await c.place(buy(lots=Decimal(1000)))).error is ErrorCode.INSUFFICIENT_MARGIN
    await c.place(buy())
    fake.open = False
    r = await c.close("AAPL")
    assert r.error is ErrorCode.MARKET_CLOSED
    assert (await c.positions())[0].stop_loss == Decimal("198")  # untouched
    assert (await c.place(buy(symbol="BRK.B"))).error is ErrorCode.MARKET_CLOSED


async def test_when_a_close_fails_the_stop_goes_back() -> None:
    fake = FakeAlpaca()
    c = await connected(fake)
    await c.place(buy(take_profit=Decimal("205")))
    assert (
        await c.close("AAPL", Decimal(4))
    ).error is ErrorCode.INVALID_VOLUME  # never leaves a part unprotected
    fake.refuse_close = 99
    with pytest.raises(ConnectionLost, match="Check it there now"):
        await c.close("AAPL")
    (p,) = await c.positions()
    assert p.stop_loss == Decimal("198")


async def test_balance_leaves_out_open_results_and_history_knows_why_it_closed() -> None:
    fake = FakeAlpaca()
    c = await connected(fake)
    await c.place(buy())
    fake.bid, fake.ask = 198.0, 198.02
    a = await c.account()
    assert a.balance == 100_000 and a.equity == Decimal("99979.8")
    stop = next(o for o in fake.book.values() if o["type"] == "stop")
    fake.fill(stop, 198.0)
    entry, out = await c.history(NOW - timedelta(days=1), NOW)
    assert entry.kind is DealKind.ENTRY and out.kind is DealKind.EXIT
    assert out.profit == Decimal("-20.2") and out.reason is CloseReason.STOP_LOSS


async def test_a_waiting_order_shows_its_stop_and_candles_come_in_pages() -> None:
    c = await connected(FakeAlpaca())
    ack = await c.place(buy(type=OrderType.LIMIT, price=Decimal("195"), stop_loss=Decimal("190")))
    assert ack.status is OrderStatus.WORKING
    (o,) = await c.orders()
    assert o.stop_loss == Decimal("190") and o.origin == "app"
    bars = await c.get_bars("AAPL", Timeframe.H1, NOW - timedelta(hours=5), NOW + timedelta(hours=1))
    assert [b.complete for b in bars] == [True, True, False]


async def test_a_real_account_is_read_only_and_a_wrong_key_is_explained() -> None:
    fake = FakeAlpaca()

    async def live(method: str, url: str, query: dict[str, str], body: Any) -> tuple[int, Any]:
        assert method == "GET"
        return await fake(method, url.replace("https://api.", "https://paper-api."), query, body)

    c = AlpacaConnector(AlpacaSettings(paper=False), send=live, now=lambda: NOW)
    await c.connect()
    assert c.is_real and not (await c.account()).trade_allowed
    assert (await c.place(buy())).error is ErrorCode.PERMISSION_DENIED

    async def wrong(*_: Any) -> tuple[int, Any]:
        return 403, {"message": "forbidden."}

    with pytest.raises(AuthFailed, match="Paper keys work only"):
        await AlpacaConnector(send=wrong).connect()
