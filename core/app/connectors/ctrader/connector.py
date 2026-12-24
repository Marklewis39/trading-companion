"""cTrader through its official Open API (T06), with JSON messages over one encrypted WebSocket.

- The user registers their own application at openapi.ctrader.com and gives the app its id, secret and an access token.
  cTrader's tokens can view or trade; the API has no message that moves money, and this connector could not send one.
- The server is chosen by account kind: demo accounts live on one address, real ones on another. A real account is
  read-only here unless ``allow_live`` is set, which the app never does.
- Every order carries our own id in its label, which cTrader keeps on the position. So after a lost answer or a restart
  the order is found again and never sent twice.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import Field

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
    SwapMode,
    SymbolSpec,
    Timeframe,
    TradingHours,
    canonical_symbol,
    lots_valid,
    price_round,
)
from app.domain.base import DomainModel
from app.domain.validation import pending_price_error, stops_error

from ..base import Capability
from ..candles import CandleStore
from ..errors import AuthFailed, ConnectionLost, MarketClosed, NotFound, RateLimited, UnknownError
from ..registry import register
from ..wsrpc import Dial, JsonSocket, dial

log = logging.getLogger(__name__)

HOSTS = {True: "wss://demo.ctraderapi.com:5036", False: "wss://live.ctraderapi.com:5036"}
SCALE = Decimal(100_000)  # prices in price and candle messages are whole numbers of 1/100000

# message numbers (ProtoOAPayloadType)
APP_AUTH, ACCOUNT_AUTH, NEW_ORDER, CANCEL, AMEND, CLOSE = 2100, 2102, 2106, 2108, 2110, 2111
ASSETS, SYMBOLS, SYMBOL_BY_ID, TRADER, RECONCILE, EXECUTION = 2112, 2114, 2116, 2121, 2124, 2126
SUBSCRIBE, SPOT, ORDER_ERROR, DEALS, BARS, ERROR = 2127, 2131, 2132, 2133, 2137, 2142
ACCOUNTS, TOKEN_GONE, DISCONNECTED, REFRESH, ORDER_DETAILS, OPEN_PNL = 2149, 2147, 2148, 2173, 2181, 2187
COMMON_ERROR, HEARTBEAT = 50, 51

FILLED, CANCELLED, EXPIRED, REJECTED = 3, 5, 6, 7  # ProtoOAExecutionType
PERIODS = {Timeframe.M1: 1, Timeframe.M5: 5, Timeframe.M15: 7, Timeframe.M30: 8, Timeframe.H1: 9, Timeframe.H4: 10,
           Timeframe.D1: 12, Timeframe.W1: 13}  # fmt: skip
ORDER_TYPES = {OrderType.MARKET: 1, OrderType.LIMIT: 2, OrderType.STOP: 3}
CURRENCIES = {"USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD", "SEK", "NOK", "DKK", "SGD", "HKD", "CNH", "MXN",
              "ZAR", "TRY", "PLN", "HUF", "CZK", "THB", "ILS"}  # fmt: skip
COINS = {"BTC", "ETH", "LTC", "XRP", "BCH", "ADA", "SOL", "DOGE", "DOT", "LINK", "XLM", "BNB", "AVAX", "UNI"}

_CODES: dict[str, ErrorCode] = {
    "NOT_ENOUGH_MONEY": ErrorCode.INSUFFICIENT_MARGIN,
    "TRADING_BAD_VOLUME": ErrorCode.INVALID_VOLUME,
    "TRADING_BAD_STOPS": ErrorCode.INVALID_STOPS,
    "TRADING_BAD_PRICES": ErrorCode.INVALID_ORDER,
    "MARKET_CLOSED": ErrorCode.MARKET_CLOSED,
    "SYMBOL_HAS_HOLIDAY": ErrorCode.MARKET_CLOSED,
    "TRADING_DISABLED": ErrorCode.PERMISSION_DENIED,
    "NO_TRADING_PERMISSIONS": ErrorCode.PERMISSION_DENIED,
    "POSITION_NOT_FOUND": ErrorCode.NOT_FOUND,
    "ORDER_NOT_FOUND": ErrorCode.NOT_FOUND,
    "ENTITY_NOT_FOUND": ErrorCode.NOT_FOUND,
    "UNABLE_TO_CANCEL_ORDER": ErrorCode.INVALID_ORDER,
}


class CTraderSettings(DomainModel):
    demo: bool = True
    account_id: int | None = Field(default=None, description="Account id or login; None = the first one")
    allow_live: bool = False
    require_stop_loss: bool = True


class Refused(Exception):
    """The server said no (a business answer, not a connection problem)."""

    def __init__(self, code: str, text: str) -> None:
        super().__init__(text or code)
        self.code = _CODES.get(code, ErrorCode.UNKNOWN)
        self.native = code


def _ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def _at(ms: Any) -> datetime:
    return datetime.fromtimestamp(int(ms) / 1000, UTC)


def _money(v: Any, digits: Any) -> Decimal:
    return Decimal(int(v or 0)).scaleb(-int(digits if digits is not None else 2))


def _reject(coid: str, code: ErrorCode, message: str) -> OrderAck:
    return OrderAck(client_order_id=coid, status=OrderStatus.REJECTED, error=code, message=message)


_DAYS = ("NONE", "MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")


def overnight(full: dict[str, Any], digits: int, name: str) -> dict[str, Any]:
    """Overnight fee fields of a symbol, as points per lot per night. The API leaves out fields at their default."""
    rates = [Decimal(str(full.get(k) or 0)) for k in ("swapLong", "swapShort")]
    if not any(rates):
        return {}
    kind = str(full.get("swapCalculationType", 0))
    if kind in ("0", "PIPS"):
        scale = Decimal(10) ** (digits - int(full.get("pipPosition", digits)))
    elif kind in ("2", "POINTS"):
        scale = Decimal(1)
    else:  # a yearly percentage needs the price, which is not known when symbols load
        log.warning("%s: overnight fee type %s is not supported, so its cost is not counted", name, kind)
        return {}
    scale *= Decimal(24) / int(full.get("swapPeriod") or 24)  # some symbols are charged several times a day
    day = str(full.get("swapRollover3Days", 1))
    number = int(day) if day.isdigit() else _DAYS.index(day)
    out = {"swap_mode": SwapMode.POINTS, "swap_long": rates[0] * scale, "swap_short": rates[1] * scale}
    return out | ({"swap_triple_weekday": number - 1} if number else {})


def asset_class(base: str, quote: str, name: str) -> AssetClass:
    if base in CURRENCIES and quote in CURRENCIES:
        return AssetClass.FX
    if base in ("XAU", "XAG", "XPT", "XPD"):
        return AssetClass.METAL
    if base in COINS:
        return AssetClass.CRYPTO_CFD
    if canonical_symbol(name) in ("USOIL", "UKOIL") or base in ("XTI", "XBR", "XNG"):
        return AssetClass.ENERGY
    return AssetClass.INDEX


def _closed_by(order: dict[str, Any], gross: int) -> CloseReason:
    if order.get("isStopOut"):
        return CloseReason.STOP_OUT
    if str(order.get("orderType")) not in ("4", "STOP_LOSS_TAKE_PROFIT"):
        return CloseReason.MANUAL
    # one order guards both sides: the price it filled at tells which one it was
    at, sl, tp = (float(order.get(k) or 0) for k in ("executionPrice", "stopPrice", "limitPrice"))
    if at and sl and tp:
        target = abs(at - tp) < abs(at - sl)
    elif sl or tp:
        target = not sl
    else:
        target = gross > 0
    return CloseReason.TAKE_PROFIT if target else CloseReason.STOP_LOSS


@register("ctrader")
class CTraderConnector:
    name = "ctrader"

    def __init__(
        self,
        settings: CTraderSettings | None = None,
        *,
        client_id: str,
        client_secret: str,
        access_token: str,
        refresh_token: str | None = None,
        on_tokens: Callable[[str, str], None] = lambda access, refresh: None,
        dial: Dial = dial,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.settings = settings or CTraderSettings()
        self._id, self._secret, self._token, self._refresh = (
            client_id,
            client_secret,
            access_token,
            refresh_token,
        )
        self._on_tokens, self._now = on_tokens, now
        self._sock = JsonSocket(HOSTS[self.settings.demo], "clientMsgId", on_message=self._heard,
                                ping={"payloadType": HEARTBEAT, "payload": {}}, ping_every=9, dial=dial)  # fmt: skip
        self._account = 0
        self._login = ""
        self._may_trade = False
        self._hedged = True
        self._leverage = Decimal(100)
        self._currency = "USD"
        self._specs: dict[str, SymbolSpec] = {}
        self._candles = CandleStore(self._load_bars, now)
        self._ids: dict[str, int] = {}
        self._names: dict[int, str] = {}
        self._lot: dict[str, int] = {}  # volume of one lot, in the protocol's hundredths of a unit
        self._prices: dict[int, dict[str, Any]] = {}
        self._subscribed: set[int] = set()
        self._listeners: set[asyncio.Queue[Quote | None]] = set()
        self._follow: dict[str, asyncio.Queue[dict[str, Any]]] = {}
        self._acks: dict[str, OrderAck] = {}
        self._reasons: dict[int, CloseReason] = {}
        self._ready = False

    # ---------------------------------------------------------------- lifecycle

    @property
    def is_demo(self) -> bool:
        return self.settings.demo

    @property
    def is_real(self) -> bool:
        return not self.settings.demo

    @property
    def connected(self) -> bool:
        return self._ready and self._sock.open

    @property
    def capabilities(self) -> frozenset[Capability]:
        return frozenset({
            Capability.MARKET_DATA, Capability.HISTORY, Capability.STREAMING, Capability.ACCOUNT_HISTORY,
            Capability.TRADING, Capability.MODIFY_SLTP, Capability.PARTIAL_CLOSE,
            Capability.HEDGING if self._hedged else Capability.NETTING,
        })  # fmt: skip

    async def connect(self) -> None:
        if self.connected:
            return
        await self.disconnect()
        await self._sock.connect()
        try:
            await self._ask(APP_AUTH, {"clientId": self._id, "clientSecret": self._secret}, account=False)
            await self._sign_in()
            await self._load()
        except Refused as e:
            await self.disconnect()
            raise AuthFailed(f"cTrader refused the sign-in: {e}") from e
        except Exception:
            await self.disconnect()
            raise
        self._ready = True

    async def _sign_in(self) -> None:
        try:
            listing = await self._ask(ACCOUNTS, {"accessToken": self._token}, account=False)
        except Refused as e:
            if self._refresh is None or "TOKEN" not in e.native:
                raise
            new = await self._ask(REFRESH, {"refreshToken": self._refresh}, account=False)
            self._token, self._refresh = str(new["accessToken"]), str(new["refreshToken"])
            self._on_tokens(self._token, self._refresh)
            listing = await self._ask(ACCOUNTS, {"accessToken": self._token}, account=False)
        self._may_trade = str(listing.get("permissionScope", 0)) in ("1", "SCOPE_TRADE")
        mine = [a for a in listing.get("ctidTraderAccount", []) if bool(a.get("isLive")) is self.is_real]
        wanted = self.settings.account_id
        if wanted is not None:
            mine = [
                a for a in mine if wanted in (int(a["ctidTraderAccountId"]), int(a.get("traderLogin") or 0))
            ]
        if not mine:
            kind = "demo" if self.is_demo else "real"
            raise AuthFailed(f"This access token has no {kind} account. Allow one when you create the token.")
        self._account = int(mine[0]["ctidTraderAccountId"])
        self._login = str(mine[0].get("traderLogin") or self._account)
        await self._ask(ACCOUNT_AUTH, {"accessToken": self._token})

    async def _load(self) -> None:
        assets = {int(a["assetId"]): str(a["name"]) for a in (await self._ask(ASSETS))["asset"]}
        trader = (await self._ask(TRADER))["trader"]
        self._currency = assets.get(int(trader["depositAssetId"]), "USD")
        self._hedged = str(trader.get("accountType", 0)) in ("0", "HEDGED")
        self._leverage = Decimal(int(trader.get("leverageInCents") or 10_000)) / 100
        light = {
            int(s["symbolId"]): s for s in (await self._ask(SYMBOLS))["symbol"] if s.get("enabled", True)
        }
        ids = list(light)
        self._specs, self._ids, self._names, self._lot, self._subscribed = {}, {}, {}, {}, set()
        for i in range(0, len(ids), 100):
            for full in (await self._ask(SYMBOL_BY_ID, {"symbolId": ids[i : i + 100]})).get("symbol", []):
                self._add_symbol(light[int(full["symbolId"])], full, assets)

    def _add_symbol(self, light: dict[str, Any], full: dict[str, Any], assets: dict[int, str]) -> None:
        sid, name = int(full["symbolId"]), str(light.get("symbolName") or full["symbolId"])
        base = assets.get(int(light.get("baseAssetId") or 0), name)
        quote = assets.get(int(light.get("quoteAssetId") or 0), "USD")
        lot = int(full.get("lotSize") or 10_000_000)
        digits = int(full["digits"])
        tick = Decimal(1).scaleb(-digits)
        size = Decimal(lot) / 100
        kind = asset_class(base, quote, name)
        in_points = str(full.get("distanceSetIn", 1)) in ("1", "SYMBOL_DISTANCE_IN_POINTS")
        self._specs[name] = SymbolSpec(
            symbol=name, asset_class=kind, base=base, quote=quote, tick_value_ccy=quote, digits=digits,
            tick_size=tick, tick_value=tick * size, contract_size=size,
            lot_min=Decimal(int(full.get("minVolume") or lot)) / lot,
            lot_max=Decimal(int(full.get("maxVolume") or lot * 1000)) / lot,
            lot_step=Decimal(int(full.get("stepVolume") or full.get("minVolume") or lot)) / lot,
            margin_rate=min(Decimal(1), 1 / max(self._leverage, Decimal(1))),
            stops_level_points=int(full.get("slDistance") or 0) if in_points else 0,
            trading_hours=TradingHours.ALWAYS if kind is AssetClass.CRYPTO_CFD else TradingHours.FX_WEEK,
            **overnight(full, digits, name),
        )  # fmt: skip
        self._ids[name], self._names[sid], self._lot[name] = sid, name, lot

    async def disconnect(self) -> None:
        self._ready = False
        await self._sock.close()
        for q in self._listeners:
            q.put_nowait(None)

    async def _ask(
        self, kind: int, payload: dict[str, Any] | None = None, *, account: bool = True
    ) -> dict[str, Any]:
        body = dict(payload or {}) | ({"ctidTraderAccountId": self._account} if account else {})
        r = await self._sock.request(
            {"payloadType": kind, "payload": body}, msg_id=f"tc{self._sock.next_id()}"
        )
        return self._checked(r)

    def _checked(self, r: dict[str, Any]) -> dict[str, Any]:
        p: dict[str, Any] = r.get("payload") or {}
        if r.get("payloadType") in (ERROR, COMMON_ERROR, ORDER_ERROR) or p.get("errorCode"):
            code, text = str(p.get("errorCode")), str(p.get("description") or "")
            if code in ("REQUEST_FREQUENCY_EXCEEDED", "BLOCKED_PAYLOAD_TYPE"):
                raise RateLimited(text or code, retry_after=float(p.get("retryAfter") or 2))
            raise Refused(code, text)
        return p

    async def _read(self, kind: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """A question whose refusal is a problem, not an answer."""
        try:
            return await self._ask(kind, payload)
        except Refused as e:
            if e.code is ErrorCode.NOT_FOUND:
                raise NotFound(str(e)) from e
            raise UnknownError(str(e)) from e

    def _heard(self, msg: dict[str, Any]) -> None:
        kind, p = msg.get("payloadType"), msg.get("payload") or {}
        if kind == SPOT:
            sid = int(p["symbolId"])
            last = self._prices.setdefault(sid, {})
            last |= {k: int(p[k]) for k in ("bid", "ask") if p.get(k)}  # only the side that changed is sent
            last["at"] = min(_at(p["timestamp"]), self._now()) if p.get("timestamp") else self._now()
            q = self._last_quote(sid)
            if q is not None:
                for listener in self._listeners:
                    listener.put_nowait(q)
        elif kind in (EXECUTION, ORDER_ERROR, ERROR, COMMON_ERROR) and msg.get("clientMsgId") in self._follow:
            self._follow[str(msg["clientMsgId"])].put_nowait(msg)
        elif kind in (TOKEN_GONE, DISCONNECTED):
            self._ready = False  # the next check signs in again

    # ---------------------------------------------------------------- prices

    def _last_quote(self, sid: int) -> Quote | None:
        p, name = self._prices.get(sid, {}), self._names.get(sid)
        if name is None or "bid" not in p or "ask" not in p:
            return None
        tick = self._specs[name].tick_size
        b, a = price_round(Decimal(p["bid"]) / SCALE, tick), price_round(Decimal(p["ask"]) / SCALE, tick)
        return Quote(symbol=name, ts=p["at"], bid=b, ask=max(a, b))

    async def list_symbols(self) -> list[SymbolSpec]:
        return list(self._specs.values())

    def _sid(self, symbol: str) -> int:
        if symbol not in self._ids:
            raise NotFound(f"This cTrader account has no market called {symbol}")
        return self._ids[symbol]

    async def _subscribe(self, sids: Sequence[int]) -> None:
        new = [s for s in sids if s not in self._subscribed]
        if new:
            try:
                await self._ask(SUBSCRIBE, {"symbolId": new, "subscribeToSpotTimestamp": True})
            except Refused as e:
                if e.native != "ALREADY_SUBSCRIBED":
                    raise UnknownError(str(e)) from e
            self._subscribed |= set(new)

    async def quote(self, symbol: str) -> Quote:
        sid = self._sid(symbol)
        await self._subscribe([sid])  # the current price follows at once
        for _ in range(60):
            q = self._last_quote(sid)
            if q is not None:
                return q
            await asyncio.sleep(0.05)
        now = self._now()
        bars = await self.get_bars(symbol, Timeframe.H1, now - timedelta(days=5), now)
        if not bars:
            raise MarketClosed(f"{symbol} is closed")
        return Quote(symbol=symbol, ts=min(bars[-1].ts_close, now), bid=bars[-1].close, ask=bars[-1].close)

    async def stream_quotes(self, symbols: Sequence[str]) -> AsyncIterator[Quote]:
        queue: asyncio.Queue[Quote | None] = asyncio.Queue()
        self._listeners.add(queue)
        try:
            await self._subscribe([self._sid(s) for s in symbols])
            while True:
                try:
                    q = await asyncio.wait_for(queue.get(), 5)
                except TimeoutError:
                    if not self._sock.open:
                        raise ConnectionLost("the price connection dropped") from None
                    continue
                if q is None:
                    raise ConnectionLost("the price connection was closed")
                if q.symbol in symbols:
                    yield q
        finally:
            self._listeners.discard(queue)

    async def get_bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        self._sid(symbol)
        return await self._candles.get(symbol, timeframe, start, end)

    async def _load_bars(
        self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[Bar]:
        sid, now = self._sid(symbol), self._now()
        tick = self._specs[symbol].tick_size
        found: dict[int, dict[str, Any]] = {}
        hi = min(end, now)
        span = timeframe.delta * 4000  # the server refuses longer spans for small candles
        while hi > start:
            lo = max(start, hi - span)
            r = await self._read(BARS, {"symbolId": sid, "period": PERIODS[timeframe], "fromTimestamp": _ms(lo),
                                        "toTimestamp": _ms(hi)})  # fmt: skip
            got = {int(b["utcTimestampInMinutes"]): b for b in r.get("trendbar", [])}
            fresh = [m for m in got if m not in found]
            found |= got
            # the newest came first: if there is more, ask for what is before
            hi = datetime.fromtimestamp(min(fresh) * 60, UTC) if r.get("hasMore") and fresh else lo
        out = []
        for minute, b in sorted(found.items()):
            opened = datetime.fromtimestamp(minute * 60, UTC)
            if not start <= opened < end:
                continue
            low = int(b["low"])
            o, h, c = (price_round(Decimal(low + int(b.get(k) or 0)) / SCALE, tick)
                       for k in ("deltaOpen", "deltaHigh", "deltaClose"))  # fmt: skip
            out.append(Bar(ts_open=opened, ts_close=opened + timeframe.delta, open=o, high=h, close=c,
                           low=price_round(Decimal(low) / SCALE, tick), tick_volume=int(b.get("volume") or 0),
                           complete=opened + timeframe.delta <= now))  # fmt: skip
        return out

    # ---------------------------------------------------------------- account

    async def account(self) -> AccountState:
        t = (await self._read(TRADER))["trader"]
        md = t.get("moneyDigits")
        balance = _money(t["balance"], md)
        pnl = await self._read(OPEN_PNL)
        rows = pnl.get("positionUnrealizedPnL", [])
        floating = sum((_money(p["netUnrealizedPnL"], pnl.get("moneyDigits")) for p in rows), Decimal(0))
        book = (await self._read(RECONCILE)).get("position", [])
        used = sum((_money(p.get("usedMargin"), p.get("moneyDigits", md)) for p in book), Decimal(0))
        return AccountState(
            account_id=f"ctrader:{self._login}", currency=self._currency, balance=balance, equity=balance + floating,
            margin_used=used, leverage=self._leverage, trade_allowed=self._blocked() is None, as_of=self._now(),
        )  # fmt: skip

    @staticmethod
    def _label(data: dict[str, Any]) -> tuple[str, str]:
        label = str(data.get("label") or "")
        return (label[3:], "app") if label.startswith("tc:") else ("", "manual")

    @staticmethod
    def _side(d: dict[str, Any]) -> Side:
        return Side.BUY if str(d["tradeSide"]) in ("1", "BUY") else Side.SELL

    async def positions(self) -> list[Position]:
        out = []
        for p in (await self._read(RECONCILE)).get("position", []):
            d = p["tradeData"]
            name = self._names.get(int(d["symbolId"]))
            if name is None or str(p.get("positionStatus", 1)) not in ("1", "POSITION_STATUS_OPEN"):
                continue
            coid, origin = self._label(d)
            tick, md = self._specs[name].tick_size, p.get("moneyDigits")
            sl, tp = (
                price_round(Decimal(str(p[k])), tick) if p.get(k) else None
                for k in ("stopLoss", "takeProfit")
            )
            out.append(Position(
                id=str(p["positionId"]), symbol=name, side=self._side(d), lots=Decimal(int(d["volume"])) / self._lot[name],
                open_price=Decimal(str(p.get("price") or 0)), open_time=_at(d.get("openTimestamp") or _ms(self._now())),
                stop_loss=sl, take_profit=tp, swap=_money(p.get("swap"), md), commission=_money(p.get("commission"), md),
                client_order_id=coid, origin=origin,
            ))  # fmt: skip
        return out

    async def orders(self) -> list[Order]:
        out = []
        for o in (await self._read(RECONCILE)).get("order", []):
            d = o["tradeData"]
            name, kind = self._names.get(int(d["symbolId"])), str(o["orderType"])
            price = o.get("limitPrice") or o.get("stopPrice")
            waiting = kind in ("2", "LIMIT", "3", "STOP", "6", "STOP_LIMIT") and not o.get("closingOrder")
            if name is None or not waiting or not price:
                continue
            coid, origin = self._label(d)
            out.append(Order(
                id=str(o["orderId"]), client_order_id=coid, symbol=name, side=self._side(d),
                type=OrderType.LIMIT if kind in ("2", "LIMIT") else OrderType.STOP,
                lots=Decimal(int(d["volume"])) / self._lot[name], price=Decimal(str(price)),
                stop_loss=Decimal(str(o["stopLoss"])) if o.get("stopLoss") else None,
                take_profit=Decimal(str(o["takeProfit"])) if o.get("takeProfit") else None, status=OrderStatus.WORKING,
                created_at=_at(d.get("openTimestamp") or _ms(self._now())), origin=origin,
            ))  # fmt: skip
        return out

    async def history(self, start: datetime, end: datetime) -> list[Deal]:
        found: dict[str, Deal] = {}
        now = self._now() + timedelta(minutes=1)
        lo, end = max(start, now - timedelta(days=730)), min(end, now)
        while lo < end:
            hi = min(end, lo + timedelta(days=7))  # the longest span the server allows
            r = await self._read(DEALS, {"fromTimestamp": _ms(lo), "toTimestamp": _ms(hi), "maxRows": 1000})
            deals = r.get("deal", [])
            for d in deals:
                deal = await self._deal(d)
                if deal is not None:
                    found[deal.id] = deal
            last = max((_at(d["executionTimestamp"]) for d in deals), default=lo)
            lo = last if r.get("hasMore") and last > lo else hi
        return sorted(found.values(), key=lambda d: d.time)

    async def _deal(self, d: dict[str, Any]) -> Deal | None:
        name = self._names.get(int(d["symbolId"]))
        if name is None or str(d.get("dealStatus")) not in ("2", "3", "FILLED", "PARTIALLY_FILLED"):
            return None
        closing, md = d.get("closePositionDetail"), d.get("moneyDigits")
        if closing:
            md = closing.get("moneyDigits", md)
        return Deal(
            id=str(d["dealId"]), symbol=name, kind=DealKind.EXIT if closing else DealKind.ENTRY,
            time=_at(d["executionTimestamp"]), position_id=str(d["positionId"]), order_id=str(d["orderId"]),
            side=self._side(d), lots=Decimal(int(d["filledVolume"])) / self._lot[name],
            price=Decimal(str(d.get("executionPrice") or 0)), commission=_money((closing or d).get("commission"), md),
            profit=_money(closing["grossProfit"], md) if closing else Decimal(0),
            swap=_money(closing["swap"], md) if closing else Decimal(0),
            reason=await self._why(int(d["orderId"]), int(closing["grossProfit"])) if closing else None,
        )  # fmt: skip

    async def _why(self, order_id: int, gross: int) -> CloseReason:
        if order_id not in self._reasons:
            try:
                order = (await self._read(ORDER_DETAILS, {"orderId": order_id}))["order"]
            except (NotFound, UnknownError):
                return CloseReason.MANUAL
            self._reasons[order_id] = _closed_by(order, gross)
        return self._reasons[order_id]

    # ---------------------------------------------------------------- trading

    def _blocked(self) -> str | None:
        if self.is_real and not self.settings.allow_live:
            return ("This is a REAL-money cTrader account. The app connects it read-only: it can practise on its prices "
                    "but not trade it.")  # fmt: skip
        return (
            None if self._may_trade else "This access token can only view. Create one with the trading scope."
        )

    async def _order(self, kind: int, payload: dict[str, Any], *, filled: bool) -> dict[str, Any]:
        """Send an order message and follow it to its end: filled (market orders), or accepted (the rest)."""
        mid = f"tc{self._sock.next_id()}"
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._follow[mid] = queue
        body = payload | {"ctidTraderAccountId": self._account}
        try:
            await self._sock.send({"clientMsgId": mid, "payloadType": kind, "payload": body})
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), 8)
                except TimeoutError as e:
                    raise ConnectionLost("cTrader did not confirm the order in time") from e
                p = self._checked(msg)
                step = int(p.get("executionType") or 0)
                if step in (REJECTED, EXPIRED) or (step == CANCELLED and kind != CANCEL):
                    raise Refused("REJECTED", "The broker did not fill the order.")
                if step == FILLED or not filled:
                    return p
        finally:
            self._follow.pop(mid, None)

    async def _find(self, coid: str) -> OrderAck | None:
        """The order with our id, if cTrader already has it."""
        for p in await self.positions():
            if p.client_order_id == coid:
                return OrderAck(client_order_id=coid, status=OrderStatus.FILLED, position_id=p.id,
                                fill_price=p.open_price, duplicate=True)  # fmt: skip
        for o in await self.orders():
            if o.client_order_id == coid:
                return OrderAck(
                    client_order_id=coid, status=OrderStatus.WORKING, order_id=o.id, duplicate=True
                )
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
            return _reject(coid, ErrorCode.NOT_FOUND, f"This account has no market called {intent.symbol}")
        if not lots_valid(spec, intent.lots):
            return _reject(coid, ErrorCode.INVALID_VOLUME, f"{intent.lots} is not an allowed size (min {spec.lot_min}, "
                           f"step {spec.lot_step}, max {spec.lot_max})")  # fmt: skip
        if self.settings.require_stop_loss and intent.stop_loss is None:
            return _reject(coid, ErrorCode.INVALID_STOPS, "Every order needs a stop loss.")
        blocked = self._blocked()
        if blocked:
            return _reject(coid, ErrorCode.PERMISSION_DENIED, blocked)
        q = await self.quote(spec.symbol)
        market, buy = intent.type is OrderType.MARKET, intent.side is Side.BUY
        entry = (
            (q.ask if buy else q.bid) if intent.price is None else price_round(intent.price, spec.tick_size)
        )
        ref = (q.bid if buy else q.ask) if market else entry
        if not market:
            err = pending_price_error(intent.side, intent.type, entry, q)
            if err:
                return _reject(coid, ErrorCode.INVALID_ORDER, err)
        sl = price_round(intent.stop_loss, spec.tick_size) if intent.stop_loss is not None else None
        tp = price_round(intent.take_profit, spec.tick_size) if intent.take_profit is not None else None
        err = stops_error(spec, intent.side, ref, sl, tp)
        if err:
            return _reject(coid, ErrorCode.INVALID_STOPS, err)
        known = await self._find(coid)
        if known is not None:
            return known

        msg: dict[str, Any] = {
            "symbolId": self._ids[spec.symbol], "orderType": ORDER_TYPES[intent.type], "tradeSide": 1 if buy else 2,
            "volume": int(intent.lots * self._lot[spec.symbol]), "label": f"tc:{coid}", "clientOrderId": coid[:50],
        }  # fmt: skip
        if market:  # market orders take the stop as a distance; the exact prices are set right after the fill
            for key, level in (("relativeStopLoss", sl), ("relativeTakeProfit", tp)):
                if level is not None:
                    msg[key] = int(abs(entry - level) * SCALE)
        else:
            msg["limitPrice" if intent.type is OrderType.LIMIT else "stopPrice"] = float(entry)
            msg |= {k: float(v) for k, v in (("stopLoss", sl), ("takeProfit", tp)) if v is not None}
            msg["timeInForce"] = 2
            if intent.expires_at is not None:
                msg |= {"timeInForce": 1, "expirationTimestamp": _ms(intent.expires_at)}
        try:
            p = await self._order(NEW_ORDER, msg, filled=market)
        except Refused as e:
            return _reject(coid, e.code, str(e))
        oid = str(p["order"]["orderId"]) if p.get("order") else None
        if not market:
            return OrderAck(client_order_id=coid, status=OrderStatus.WORKING, order_id=oid)
        pos, deal = p.get("position") or {}, p.get("deal") or {}
        pid = str(pos.get("positionId") or deal.get("positionId"))
        price = deal.get("executionPrice") or pos.get("price")
        if sl is not None or tp is not None:
            # If this fails the trade is still protected: it already has the stop as a distance from its fill price.
            with contextlib.suppress(Refused, ConnectionLost):
                await self._amend(pid, sl, tp)
        return OrderAck(client_order_id=coid, status=OrderStatus.FILLED, order_id=oid, position_id=pid,
                        fill_price=Decimal(str(price)) if price else None)  # fmt: skip

    async def _amend(self, pid: str, sl: Decimal | None, tp: Decimal | None) -> None:
        body: dict[str, Any] = {"positionId": int(pid)}
        body |= {k: float(v) for k, v in (("stopLoss", sl), ("takeProfit", tp)) if v is not None}
        await self._order(AMEND, body, filled=False)

    async def modify(
        self, target_id: str, *, stop_loss: Decimal | None = None, take_profit: Decimal | None = None
    ) -> OrderAck:
        pos = next((p for p in await self.positions() if p.id == target_id), None)
        if pos is None:
            return _reject("", ErrorCode.NOT_FOUND, "That trade is no longer open.")
        blocked = self._blocked()
        if blocked:
            return _reject(pos.client_order_id, ErrorCode.PERMISSION_DENIED, blocked)
        spec, q = self._specs[pos.symbol], await self.quote(pos.symbol)
        # cTrader removes a side that is left out, so the current one is always sent along
        sl = price_round(stop_loss, spec.tick_size) if stop_loss is not None else pos.stop_loss
        tp = price_round(take_profit, spec.tick_size) if take_profit is not None else pos.take_profit
        err = stops_error(spec, pos.side, q.bid if pos.side is Side.BUY else q.ask, sl, tp)
        if err:
            return _reject(pos.client_order_id, ErrorCode.INVALID_STOPS, err)
        try:
            await self._amend(target_id, sl, tp)
        except Refused as e:
            return _reject(pos.client_order_id, e.code, str(e))
        return OrderAck(client_order_id=pos.client_order_id, status=OrderStatus.FILLED, position_id=target_id)

    async def cancel(self, order_id: str) -> OrderAck:
        order = next((o for o in await self.orders() if o.id == order_id), None)
        if order is None:
            return _reject("", ErrorCode.NOT_FOUND, "That order is no longer waiting.")
        blocked = self._blocked()
        if blocked:
            return _reject(order.client_order_id, ErrorCode.PERMISSION_DENIED, blocked)
        try:
            await self._order(CANCEL, {"orderId": int(order_id)}, filled=False)
        except Refused as e:
            return _reject(order.client_order_id, e.code, str(e))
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
        size = min(lots, pos.lots) if lots is not None else pos.lots
        if size <= 0 or (size != pos.lots and not lots_valid(self._specs[pos.symbol], size)):
            return _reject(pos.client_order_id, ErrorCode.INVALID_VOLUME, f"{lots} is not an allowed size")
        volume = int(size * self._lot[pos.symbol])
        try:
            p = await self._order(CLOSE, {"positionId": int(position_id), "volume": volume}, filled=True)
        except Refused as e:
            return _reject(pos.client_order_id, e.code, str(e))
        price = (p.get("deal") or {}).get("executionPrice")
        return OrderAck(client_order_id=client_order_id or pos.client_order_id, status=OrderStatus.FILLED,
                        position_id=position_id, fill_price=Decimal(str(price)) if price else None)  # fmt: skip
