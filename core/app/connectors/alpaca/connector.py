"""Alpaca (T06): US shares and funds, with their free paper-trading account first.

- Alpaca's keys have no permissions to choose from, and its trading address also has endpoints that move coins out.
  So this connector can only reach the paths in ``ALLOWED``: accounts, positions, orders, markets and prices. Anything
  else raises before a request is made. A real account is read-only, like everywhere in the app.
- Stops are real orders at Alpaca ("bracket" orders), so they also work while this PC is off.
- Whole shares only: Alpaca does not attach stops to parts of a share. Its coins cannot have an attached stop either,
  so they are left out; use the crypto connector for those.
- Positions are netted: one per share, and its id is the share's symbol.
- Only shares that can be borrowed easily are listed, so every market can be traded in both directions.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from app.domain import (
    AccountState,
    AssetClass,
    Bar,
    CloseReason,
    Deal,
    DealKind,
    ErrorCode,
    Order,
    OrderAck,
    OrderIntent,
    OrderStatus,
    OrderType,
    Position,
    Quote,
    Side,
    SymbolSpec,
    Timeframe,
    TradingHours,
    lots_valid,
    price_round,
)
from app.domain.base import DomainModel
from app.domain.validation import pending_price_error, stops_error

from ..base import Capability
from ..candles import CandleStore
from ..errors import (
    AuthFailed,
    ConnectionLost,
    MarketClosed,
    NotFound,
    PermissionDenied,
    RateLimited,
    UnknownError,
)
from ..registry import register

PAPER, LIVE, DATA = (
    "https://paper-api.alpaca.markets",
    "https://api.alpaca.markets",
    "https://data.alpaca.markets",
)
# the only things this connector can ask for, whatever the rest of the code does
ALLOWED = re.compile(
    r"(GET /v2/(account|clock|assets|positions|orders)|GET /v2/orders:by_client_order_id|GET /v2/account/activities/FILL"
    r"|POST /v2/orders|(GET|PATCH|DELETE) /v2/orders/[\w-]+|DELETE /v2/positions/[A-Z][A-Z.]*"
    r"|GET /v2/stocks/(bars|quotes/latest))"
)
FRAMES = {Timeframe.M1: "1Min", Timeframe.M5: "5Min", Timeframe.M15: "15Min", Timeframe.M30: "30Min",
          Timeframe.H1: "1Hour", Timeframe.H4: "4Hour", Timeframe.D1: "1Day", Timeframe.W1: "1Week"}  # fmt: skip
EXCHANGES = {"NYSE", "NASDAQ", "ARCA", "AMEX", "BATS"}
OPEN_STATES = {
    "new",
    "accepted",
    "held",
    "pending_new",
    "partially_filled",
    "accepted_for_bidding",
    "pending_replace",
}
DEAD_STATES = {"canceled", "expired", "rejected", "suspended", "done_for_day"}

# (method, address, query, body) -> (status, answer)
Send = Callable[[str, str, dict[str, str], dict[str, Any] | None], Awaitable[tuple[int, Any]]]


class AlpacaSettings(DomainModel):
    paper: bool = True
    allow_live: bool = False
    require_stop_loss: bool = True
    feed: str = "iex"  # the free price feed
    poll_interval_s: float = 1.0


def _reject(coid: str, code: ErrorCode, message: str) -> OrderAck:
    return OrderAck(client_order_id=coid, status=OrderStatus.REJECTED, error=code, message=message)


def _time(text: Any, fallback: datetime) -> datetime:
    """Alpaca sends nanoseconds; Python takes microseconds."""
    if not text:
        return fallback
    return datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", str(text)).replace("Z", "+00:00"))


def _ours(order: dict[str, Any]) -> str:
    """Our own order id, or "" for an order placed elsewhere (Alpaca gives every order an id)."""
    coid = str(order.get("client_order_id") or "")
    return coid[3:] if coid.startswith("tc-") else ""


def _dec(v: Any) -> Decimal:
    return Decimal(str(v)) if v not in (None, "") else Decimal(0)


class Http:
    """One HTTPS connection pool with the two key headers."""

    def __init__(self, key_id: str, secret: str) -> None:
        import httpx

        self._client = httpx.AsyncClient(
            timeout=15,
            headers={"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret},
            follow_redirects=False,
        )

    async def __call__(
        self, method: str, url: str, query: dict[str, str], body: dict[str, Any] | None
    ) -> tuple[int, Any]:
        import httpx

        try:
            r = await self._client.request(method, url, params=query, json=body)
        except httpx.HTTPError as e:
            raise ConnectionLost(f"Alpaca did not answer ({type(e).__name__})") from e
        try:
            return r.status_code, r.json() if r.content else None
        except ValueError:
            return r.status_code, None


@register("alpaca")
class AlpacaConnector:
    name = "alpaca"

    def __init__(
        self,
        settings: AlpacaSettings | None = None,
        *,
        key_id: str = "",
        secret: str = "",
        send: Send | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self.settings = settings or AlpacaSettings()
        self._keys, self._override, self._send = (key_id, secret), send, send
        self._now, self._sleep = now, sleep
        self._specs: dict[str, SymbolSpec] = {}
        self._candles = CandleStore(self._load_bars, now, sleep)
        self._acks: dict[str, OrderAck] = {}
        self._account_id = ""
        self._connected = False

    # ---------------------------------------------------------------- lifecycle

    @property
    def is_demo(self) -> bool:
        return self.settings.paper

    @property
    def is_real(self) -> bool:
        return not self.settings.paper

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def capabilities(self) -> frozenset[Capability]:
        return frozenset({Capability.MARKET_DATA, Capability.HISTORY, Capability.STREAMING, Capability.TRADING,
                          Capability.NETTING, Capability.MODIFY_SLTP, Capability.ACCOUNT_HISTORY})  # fmt: skip

    async def connect(self) -> None:
        if self._connected:
            return
        if self._override is None:
            self._send = Http(*self._keys)
        acct = await self._api("GET", "/v2/account")
        self._account_id = str(acct.get("account_number") or acct.get("id"))
        for a in await self._api("GET", "/v2/assets", {"status": "active", "asset_class": "us_equity"}):
            if (
                all(a.get(k) for k in ("tradable", "easy_to_borrow", "marginable"))
                and a.get("exchange") in EXCHANGES
                and re.fullmatch(r"[A-Z][A-Z.]*", str(a["symbol"]))
            ):
                self._specs[a["symbol"]] = self._spec(a)
        self._connected = True

    @staticmethod
    def _spec(a: dict[str, Any]) -> SymbolSpec:
        tick, rate = Decimal("0.01"), min(Decimal(1), max(Decimal("0.25"), _dec(a.get("margin_requirement_long") or 50) / 100))  # fmt: skip
        return SymbolSpec(symbol=a["symbol"], asset_class=AssetClass.STOCK, base=a["symbol"], quote="USD",
                          tick_value_ccy="USD", digits=2, tick_size=tick, tick_value=tick, contract_size=Decimal(1),
                          lot_min=Decimal(1), lot_max=Decimal(100_000), lot_step=Decimal(1), margin_rate=rate,
                          stops_level_points=1, trading_hours=TradingHours.FX_WEEK)  # fmt: skip

    async def disconnect(self) -> None:
        self._connected = False
        if isinstance(self._send, Http):
            await self._send._client.aclose()

    async def _api(self, method: str, path: str, query: dict[str, str] | None = None,
                   body: dict[str, Any] | None = None) -> Any:  # fmt: skip
        status, answer = await self._raw(method, path, query, body)
        if status < 300:
            return answer
        text = (
            str((answer or {}).get("message") or f"error {status}")
            if isinstance(answer, dict)
            else f"error {status}"
        )
        if status == 401 or (status == 403 and path == "/v2/account"):
            raise AuthFailed("Alpaca refused the key. Paper keys work only with the paper account, real keys only with the real one.")  # fmt: skip
        if status == 429:
            raise RateLimited(text, retry_after=5)
        if status >= 500:
            raise ConnectionLost(f"Alpaca has a problem ({status})")
        if status == 404:
            raise NotFound(text)
        raise UnknownError(text)

    async def _raw(self, method: str, path: str, query: dict[str, str] | None = None,
                   body: dict[str, Any] | None = None) -> tuple[int, Any]:  # fmt: skip
        if not ALLOWED.fullmatch(f"{method} {path}"):
            raise PermissionDenied(f"The app never uses {method} {path}")
        if self._send is None:
            raise ConnectionLost("not connected")
        host = DATA if path.startswith("/v2/stocks/") else PAPER if self.settings.paper else LIVE
        return await self._send(method, host + path, query or {}, body)

    # ---------------------------------------------------------------- prices

    async def list_symbols(self) -> list[SymbolSpec]:
        return list(self._specs.values())

    def _known(self, symbol: str) -> SymbolSpec:
        if symbol not in self._specs:
            raise NotFound(f"Alpaca has no share called {symbol}")
        return self._specs[symbol]

    async def get_bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        self._known(symbol)
        return await self._candles.get(symbol, timeframe, start, end)

    async def _load_bars(
        self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[Bar]:
        spec, now = self._known(symbol), self._now()
        query = {"symbols": symbol, "timeframe": FRAMES[timeframe], "start": start.isoformat(),
                 "end": min(end, now).isoformat(), "limit": "10000", "adjustment": "split", "feed": self.settings.feed}  # fmt: skip
        out: list[Bar] = []
        while True:
            r = await self._api("GET", "/v2/stocks/bars", query)
            for b in (r.get("bars") or {}).get(symbol) or []:
                t = _time(b["t"], now)
                if not start <= t < end:
                    continue
                o, h, low, c = (price_round(_dec(b[k]), spec.tick_size) for k in "ohlc")
                out.append(Bar(ts_open=t, ts_close=t + timeframe.delta, open=o, high=max(h, o, c), low=min(low, o, c),
                               close=c, tick_volume=int(b.get("n") or 0), real_volume=_dec(b.get("v")),
                               complete=t + timeframe.delta <= now))  # fmt: skip
            if not r.get("next_page_token"):
                return out
            query |= {"page_token": str(r["next_page_token"])}

    async def _quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        r = await self._api(
            "GET", "/v2/stocks/quotes/latest", {"symbols": ",".join(symbols), "feed": self.settings.feed}
        )
        out, now = {}, self._now()
        for name, q in (r.get("quotes") or {}).items():
            bid, ask = _dec(q.get("bp")), _dec(q.get("ap"))
            if bid > 0 and ask > 0 and name in self._specs:  # one side is empty outside trading hours
                out[name] = Quote(
                    symbol=name, ts=min(_time(q.get("t"), now), now), bid=bid, ask=max(ask, bid)
                )
        return out

    async def quote(self, symbol: str) -> Quote:
        self._known(symbol)
        q = (await self._quotes([symbol])).get(symbol)
        if q is not None:
            return q
        now = self._now()
        bars = await self.get_bars(symbol, Timeframe.H1, now - timedelta(days=7), now)
        if not bars:
            raise MarketClosed(f"no price for {symbol}")
        return Quote(symbol=symbol, ts=min(bars[-1].ts_close, now), bid=bars[-1].close, ask=bars[-1].close)

    async def stream_quotes(self, symbols: Sequence[str]) -> AsyncIterator[Quote]:
        """All symbols in one question a second: far below the limit of 200 questions a minute."""
        seen: dict[str, datetime] = {}
        while True:
            for name, q in (await self._quotes(symbols)).items():
                if seen.get(name) != q.ts:
                    seen[name] = q.ts
                    yield q
            await self._sleep(self.settings.poll_interval_s)

    # ---------------------------------------------------------------- account

    async def account(self) -> AccountState:
        a = await self._api("GET", "/v2/account")
        # cash drops when shares are bought: the balance is what the account is worth without the open results
        rows = await self._api("GET", "/v2/positions")
        floating = sum((_dec(p.get("unrealized_pl")) for p in rows), Decimal(0))
        return AccountState(account_id=f"alpaca:{self._account_id}", currency=str(a.get("currency") or "USD"),
                            balance=_dec(a.get("equity")) - floating, equity=_dec(a.get("equity")),
                            margin_used=_dec(a.get("initial_margin")), leverage=_dec(a.get("multiplier")) or None,
                            trade_allowed=not a.get("trading_blocked") and not a.get("account_blocked")
                            and (self.is_demo or self.settings.allow_live), as_of=self._now())  # fmt: skip

    async def _orders(self, status: str, symbols: Sequence[str] = ()) -> list[dict[str, Any]]:
        """Orders and the stops and targets attached to them, newest first."""
        query = {"status": status, "limit": "500", "nested": "true", "direction": "desc"}
        rows = await self._api(
            "GET", "/v2/orders", query | ({"symbols": ",".join(symbols)} if symbols else {})
        )
        flat: list[dict[str, Any]] = []
        for o in rows:
            flat.append(o)
            flat += [leg | {"_parent": o["id"]} for leg in o.get("legs") or []]
        return flat

    @staticmethod
    def _guards(
        symbol: str, side: Side, orders: list[dict[str, Any]]
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """(stop order, target order) protecting an open position."""
        out = "sell" if side is Side.BUY else "buy"
        mine = [
            o for o in orders if o["symbol"] == symbol and o["side"] == out and o["status"] in OPEN_STATES
        ]
        stop = next((o for o in mine if o["type"] in ("stop", "stop_limit", "trailing_stop")), None)
        return stop, next((o for o in mine if o["type"] == "limit"), None)

    async def positions(self) -> list[Position]:
        rows = [p for p in await self._api("GET", "/v2/positions") if p.get("asset_class") == "us_equity"]
        # every status, because a stop can be listed only under the filled order that opened the trade
        book = await self._orders("all", [p["symbol"] for p in rows]) if rows else []
        out = []
        for p in rows:
            side = Side.BUY if p.get("side") == "long" else Side.SELL
            stop, target = self._guards(p["symbol"], side, book)
            entry = next((o for o in book if o["symbol"] == p["symbol"] and o["side"] == side.value
                          and o["status"] == "filled" and "_parent" not in o), {})  # fmt: skip
            coid = _ours(entry)
            out.append(Position(
                id=p["symbol"], symbol=p["symbol"], side=side, lots=abs(_dec(p["qty"])),
                open_price=_dec(p["avg_entry_price"]), open_time=_time(entry.get("filled_at"), self._now()),
                stop_loss=_dec(stop["stop_price"]) if stop and stop.get("stop_price") else None,
                take_profit=_dec(target["limit_price"]) if target else None, client_order_id=coid,
                origin="app" if coid else "manual",
            ))  # fmt: skip
        return out

    async def orders(self) -> list[Order]:
        held = {p["symbol"]: p for p in await self._api("GET", "/v2/positions")}
        out = []
        for o in await self._orders("open"):
            price = o.get("stop_price") or o.get("limit_price")
            if (
                o["status"] not in OPEN_STATES
                or "_parent" in o
                or o["type"] not in ("limit", "stop")
                or not price
            ):
                continue
            side = Side.BUY if o["side"] == "buy" else Side.SELL
            pos = held.get(o["symbol"])
            if pos is not None and (pos.get("side") == "long") is (side is Side.SELL):
                continue  # it guards an open position
            legs = o.get("legs") or []
            out.append(Order(
                id=o["id"], client_order_id=_ours(o), symbol=o["symbol"], side=side,
                type=OrderType.LIMIT if o["type"] == "limit" else OrderType.STOP, lots=_dec(o["qty"]), price=_dec(price),
                stop_loss=next((_dec(x["stop_price"]) for x in legs if x.get("stop_price")), None),
                take_profit=next((_dec(x["limit_price"]) for x in legs if x["type"] == "limit"), None),
                status=OrderStatus.WORKING, created_at=_time(o.get("created_at"), self._now()),
                origin="app" if _ours(o) else "manual",
            ))  # fmt: skip
        return out

    async def history(self, start: datetime, end: datetime) -> list[Deal]:
        """Alpaca lists fills, not results. Fills are replayed from 60 days earlier so the profit of each exit is known."""
        fills: list[dict[str, Any]] = []
        since = max(start - timedelta(days=60), self._now() - timedelta(days=730))
        query = {"after": since.isoformat(), "direction": "asc", "page_size": "100"}
        while True:
            page = await self._api("GET", "/v2/account/activities/FILL", query)
            fills += page
            if len(page) < 100:
                break
            query |= {"page_token": str(page[-1]["id"])}
        kinds = {str(o["id"]): o["type"] for o in await self._closed_orders(since)} if fills else {}
        book: dict[str, tuple[Decimal, Decimal]] = {}  # symbol -> (signed shares, average price)
        out: list[Deal] = []
        for f in fills:
            name, qty, price = str(f["symbol"]), _dec(f["qty"]), _dec(f["price"])
            side = Side.BUY if f["side"] == "buy" else Side.SELL
            held, avg = book.get(name, (Decimal(0), Decimal(0)))
            closing = min(qty, abs(held)) if held * side.sign < 0 else Decimal(0)
            at = _time(f["transaction_time"], self._now())
            oid = str(f.get("order_id") or "") or None
            for size, kind in ((closing, DealKind.EXIT), (qty - closing, DealKind.ENTRY)):
                if size <= 0:
                    continue
                profit = (price - avg) * size * -side.sign if kind is DealKind.EXIT else Decimal(0)
                why = {"stop": CloseReason.STOP_LOSS, "limit": CloseReason.TAKE_PROFIT}.get(kinds.get(oid or "", ""), CloseReason.MANUAL)  # fmt: skip
                if start <= at <= end:
                    out.append(Deal(id=f"{f['id']}-{kind.value}", symbol=name, kind=kind, time=at, position_id=name,
                                    order_id=oid, side=side, lots=size, price=price, profit=profit,
                                    reason=why if kind is DealKind.EXIT else None))  # fmt: skip
                if kind is DealKind.EXIT:
                    held += size * side.sign
                else:
                    avg = (avg * abs(held) + price * size) / (abs(held) + size)
                    held += size * side.sign
            book[name] = (held, avg)
        return out

    async def _closed_orders(self, since: datetime) -> list[dict[str, Any]]:
        rows = await self._api("GET", "/v2/orders", {"status": "closed", "limit": "500", "nested": "false",
                                                     "after": since.isoformat(), "direction": "desc"})  # fmt: skip
        return list(rows)

    # ---------------------------------------------------------------- trading

    def _blocked(self) -> str | None:
        if self.is_real and not self.settings.allow_live:
            return ("This is a REAL-money Alpaca account. The app connects it read-only: it can practise on its prices "
                    "but not trade it.")  # fmt: skip
        return None

    async def place(self, intent: OrderIntent) -> OrderAck:
        coid = intent.client_order_id
        if coid in self._acks:
            return self._acks[coid].model_copy(update={"duplicate": True})
        ack = await self._place(intent)
        if ack.ok:
            self._acks[coid] = ack
        return ack

    async def _place(self, intent: OrderIntent) -> OrderAck:
        coid, spec = intent.client_order_id, self._specs.get(intent.symbol)
        if spec is None:
            return _reject(coid, ErrorCode.NOT_FOUND, f"Alpaca has no share called {intent.symbol}")
        if not lots_valid(spec, intent.lots):
            return _reject(
                coid, ErrorCode.INVALID_VOLUME, f"{intent.lots} is not possible: whole shares only, from 1."
            )
        if self.settings.require_stop_loss and intent.stop_loss is None:
            return _reject(coid, ErrorCode.INVALID_STOPS, "Every order needs a stop loss.")
        blocked = self._blocked()
        if blocked:
            return _reject(coid, ErrorCode.PERMISSION_DENIED, blocked)
        market, buy = intent.type is OrderType.MARKET, intent.side is Side.BUY
        known = await self._by_id(coid)
        if known is not None:  # an earlier try did arrive
            return await self._ack(intent, known, duplicate=True)
        if market and not (await self._api("GET", "/v2/clock")).get("is_open"):
            return _reject(coid, ErrorCode.MARKET_CLOSED, "The US stock market is closed now.")
        if any(p.symbol == spec.symbol for p in await self.positions()):
            return _reject(coid, ErrorCode.INVALID_ORDER, f"There is already an open {spec.symbol} trade. Alpaca keeps one "
                           "per share, so a second one would mix up their stops.")  # fmt: skip
        q = await self.quote(spec.symbol)
        ref = q.bid if buy else q.ask
        if intent.price is not None:
            ref = price_round(intent.price, spec.tick_size)
            err = pending_price_error(intent.side, intent.type, ref, q)
            if err:
                return _reject(coid, ErrorCode.INVALID_ORDER, err)
        sl = price_round(intent.stop_loss, spec.tick_size) if intent.stop_loss is not None else None
        tp = price_round(intent.take_profit, spec.tick_size) if intent.take_profit is not None else None
        err = stops_error(spec, intent.side, ref, sl, tp)
        if err:
            return _reject(coid, ErrorCode.INVALID_STOPS, err)
        body: dict[str, Any] = {"symbol": spec.symbol, "qty": str(int(intent.lots)), "side": intent.side.value,
                                "type": intent.type.value, "time_in_force": "gtc", "client_order_id": f"tc-{coid}"}  # fmt: skip
        if intent.price is not None:
            body["limit_price" if intent.type is OrderType.LIMIT else "stop_price"] = str(ref)
        if sl is not None or tp is not None:
            body["order_class"] = "bracket" if sl is not None and tp is not None else "oto"
            body |= {"stop_loss": {"stop_price": str(sl)}} if sl is not None else {}
            body |= {"take_profit": {"limit_price": str(tp)}} if tp is not None else {}
        status, o = await self._raw("POST", "/v2/orders", None, body)
        if status in (403, 422):
            known = await self._by_id(coid)
            if known is not None:
                return await self._ack(intent, known, duplicate=True)
            text = str((o or {}).get("message"))
            code = (
                ErrorCode.INSUFFICIENT_MARGIN if "insufficient" in text.lower() else ErrorCode.INVALID_ORDER
            )
            return _reject(coid, code, f"Alpaca refused the order: {text}")
        if status == 429:
            raise RateLimited("too many requests", retry_after=5)
        if status >= 300:
            raise ConnectionLost(f"Alpaca has a problem ({status})")
        return await self._ack(intent, o)

    async def _by_id(self, coid: str) -> dict[str, Any] | None:
        status, o = await self._raw("GET", "/v2/orders:by_client_order_id", {"client_order_id": f"tc-{coid}"})
        if status >= 300 and status != 404:
            raise ConnectionLost(f"Alpaca has a problem ({status})")
        return o if status < 300 else None

    async def _ack(self, intent: OrderIntent, o: dict[str, Any], *, duplicate: bool = False) -> OrderAck:
        coid = intent.client_order_id
        if intent.type is OrderType.MARKET:
            o = await self._until_filled(o)
        if o.get("status") == "filled":
            return OrderAck(client_order_id=coid, status=OrderStatus.FILLED, order_id=str(o["id"]), duplicate=duplicate,
                            position_id=intent.symbol, fill_price=_dec(o.get("filled_avg_price")))  # fmt: skip
        if o.get("status") in DEAD_STATES:
            return _reject(
                coid, ErrorCode.INVALID_ORDER, f"Alpaca did not fill the order ({o.get('status')})."
            )
        return OrderAck(
            client_order_id=coid, status=OrderStatus.WORKING, order_id=str(o["id"]), duplicate=duplicate
        )

    async def _until_filled(self, o: dict[str, Any], tries: int = 20) -> dict[str, Any]:
        for _ in range(tries):
            if o.get("status") == "filled" or o.get("status") in DEAD_STATES:
                break
            await self._sleep(0.25)
            o = await self._api("GET", f"/v2/orders/{o['id']}")
        return o

    async def modify(
        self, target_id: str, *, stop_loss: Decimal | None = None, take_profit: Decimal | None = None
    ) -> OrderAck:
        pos = next((p for p in await self.positions() if p.id == target_id), None)
        if pos is None:
            return _reject("", ErrorCode.NOT_FOUND, "That trade is no longer open.")
        coid, spec = pos.client_order_id, self._specs[pos.symbol]
        blocked = self._blocked()
        if blocked:
            return _reject(coid, ErrorCode.PERMISSION_DENIED, blocked)
        sl = price_round(stop_loss, spec.tick_size) if stop_loss is not None else None
        tp = price_round(take_profit, spec.tick_size) if take_profit is not None else None
        q = await self.quote(pos.symbol)
        err = stops_error(spec, pos.side, q.bid if pos.side is Side.BUY else q.ask, sl, tp)
        if err:
            return _reject(coid, ErrorCode.INVALID_STOPS, err)
        stop, target = self._guards(pos.symbol, pos.side, await self._orders("all", [pos.symbol]))
        for new, old, order, key in (
            (sl, pos.stop_loss, stop, "stop_price"),
            (tp, pos.take_profit, target, "limit_price"),
        ):
            if new is None or new == old:
                continue
            if order is None:
                return _reject(
                    coid,
                    ErrorCode.INVALID_STOPS,
                    "This trade has no such order at Alpaca to move. Add it there.",
                )
            status, answer = await self._raw("PATCH", f"/v2/orders/{order['id']}", None, {key: str(new)})
            if status >= 300:
                return _reject(
                    coid, ErrorCode.INVALID_STOPS, f"Alpaca refused: {(answer or {}).get('message')}"
                )
        return OrderAck(client_order_id=coid, status=OrderStatus.FILLED, position_id=target_id)

    async def cancel(self, order_id: str) -> OrderAck:
        order = next((o for o in await self.orders() if o.id == order_id), None)
        if order is None:
            return _reject("", ErrorCode.NOT_FOUND, "That order is no longer waiting.")
        blocked = self._blocked()
        if blocked:
            return _reject(order.client_order_id, ErrorCode.PERMISSION_DENIED, blocked)
        status, answer = await self._raw("DELETE", f"/v2/orders/{order_id}")
        if status >= 300:
            return _reject(order.client_order_id, ErrorCode.INVALID_ORDER, str((answer or {}).get("message")))
        return OrderAck(
            client_order_id=order.client_order_id, status=OrderStatus.CANCELLED, order_id=order_id
        )

    async def close(
        self, position_id: str, lots: Decimal | None = None, *, client_order_id: str | None = None
    ) -> OrderAck:
        pos = next((p for p in await self.positions() if p.id == position_id), None)
        if pos is None:
            return _reject(client_order_id or "", ErrorCode.NOT_FOUND, "That trade is no longer open.")
        blocked = self._blocked()
        if blocked:
            return _reject(pos.client_order_id, ErrorCode.PERMISSION_DENIED, blocked)
        if lots is not None and lots < pos.lots:
            return _reject(pos.client_order_id, ErrorCode.INVALID_VOLUME, "At Alpaca a trade with a stop can only be closed "
                           "whole: closing a part would leave the rest without its stop for a moment.")  # fmt: skip
        if not (await self._api("GET", "/v2/clock")).get("is_open"):
            return _reject(pos.client_order_id, ErrorCode.MARKET_CLOSED, "The US stock market is closed now. The stop stays in place.")  # fmt: skip
        # the stop and target hold the shares: they go first, then the shares at once
        stop, target = self._guards(pos.symbol, pos.side, await self._orders("all", [pos.symbol]))
        for o in (target, stop):
            if o is not None:
                await self._raw("DELETE", f"/v2/orders/{o['id']}")
        coid, text = client_order_id or pos.client_order_id, "no answer"
        for _ in range(20):
            try:
                status, o = await self._raw("DELETE", f"/v2/positions/{position_id}")
                if status < 300:
                    o = await self._until_filled(o)
            except (ConnectionLost, RateLimited):
                break
            if status == 404:
                return _reject(coid, ErrorCode.NOT_FOUND, "That trade closed by itself a moment ago.")
            if status < 300:
                if o.get("status") != "filled":
                    text = f"the closing order is {o.get('status')}"
                    break
                return OrderAck(client_order_id=coid, status=OrderStatus.FILLED, order_id=str(o["id"]),
                                position_id=position_id, fill_price=_dec(o.get("filled_avg_price")) or None)  # fmt: skip
            text = str((o or {}).get("message"))
            await self._sleep(0.25)  # the cancelled stop has not let go of the shares yet
        await self._guard_again(pos)
        raise ConnectionLost(f"Alpaca did not confirm closing {position_id}: {text}. Check it there now.")

    async def _guard_again(self, pos: Position) -> None:
        """The close failed after its stop was taken off: put the stop back, if the shares are still there."""
        if pos.stop_loss is None or not any(p.id == pos.id for p in await self.positions()):
            return
        await self._raw("POST", "/v2/orders", None, {
            "symbol": pos.symbol, "qty": str(int(pos.lots)), "side": pos.side.opposite.value, "type": "stop",
            "stop_price": str(pos.stop_loss), "time_in_force": "gtc",
        })  # fmt: skip
