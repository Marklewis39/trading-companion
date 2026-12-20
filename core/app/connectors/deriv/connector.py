"""Live prices from Deriv's public connection (T06): forex, gold, indices, crypto and synthetic markets, with no
account and no key.

Prices only, on purpose. Deriv's own API trades options and multipliers, where the size is a stake and not a lot, so
the app's stop-loss and lot-size rules do not fit it. To trade at Deriv, connect its MetaTrader 5 account instead.
Nothing here can read an account, trade or move money: the connection is never signed in.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, NoReturn

from app.domain import (
    AccountState,
    AssetClass,
    Bar,
    Deal,
    Order,
    OrderAck,
    OrderIntent,
    Position,
    Quote,
    SymbolSpec,
    Timeframe,
    TradingHours,
)

from ..base import Capability
from ..candles import CandleStore
from ..errors import ConnectionLost, MarketClosed, NotFound, PermissionDenied, RateLimited, UnknownError
from ..registry import register
from ..wsrpc import Dial, JsonSocket, dial

URL = "wss://api.derivws.com/trading/v1/options/ws/public"
PAGE = 5000  # most candles Deriv sends at once

# Deriv's code -> (the app's name, quote currency)
INDICES = {
    "OTC_DJI": ("US30", "USD"), "OTC_SPC": ("US500", "USD"), "OTC_NDX": ("NAS100", "USD"),
    "OTC_GDAXI": ("GER40", "EUR"), "OTC_FTSE": ("UK100", "GBP"), "OTC_N225": ("JP225", "JPY"),
    "OTC_FCHI": ("FRA40", "EUR"), "OTC_AS51": ("AUS200", "AUD"), "OTC_HSI": ("HK50", "HKD"),
    "OTC_SX5E": ("EU50", "EUR"), "OTC_SSMI": ("SUI20", "CHF"), "OTC_AEX": ("NETH25", "EUR"),
}  # fmt: skip
METAL_LOT = {"XAU": Decimal(100), "XAG": Decimal(5000), "XPT": Decimal(100), "XPD": Decimal(100)}


def name_of(code: str) -> str:
    if code in INDICES:
        return INDICES[code][0]
    return code[3:] if code[:3] in ("frx", "cry") else code


def spec_from(row: dict[str, Any]) -> SymbolSpec:
    """Contract sizes are the usual ones (1 lot = 100,000 of a currency, 100 oz of gold, 1 index): this connection
    does not give a broker's own. Manual mode lets the user enter theirs."""
    code = str(row["underlying_symbol"])
    name = name_of(code)
    tick = Decimal(str(row["pip_size"])).normalize()
    market = str(row["market"])
    asset, base, quote, size, rate = AssetClass.INDEX, name, "USD", Decimal(1), Decimal("0.05")
    if market == "forex":
        asset, base, quote, size, rate = AssetClass.FX, name[:3], name[3:], Decimal(100000), Decimal("0.0333")
    elif market == "commodities":
        asset, base, quote, size = AssetClass.METAL, name[:3], name[3:], METAL_LOT.get(name[:3], Decimal(1))
    elif market == "cryptocurrency":
        asset, base, quote, rate = AssetClass.CRYPTO_CFD, name[:-3], name[-3:], Decimal("0.5")
    elif code in INDICES:
        quote = INDICES[code][1]
    always = market == "cryptocurrency" or (market == "synthetic_index" and not code.startswith("WLD"))
    exponent = tick.as_tuple().exponent
    return SymbolSpec(
        symbol=name, asset_class=asset, base=base, quote=quote, tick_value_ccy=quote,
        digits=max(0, -int(exponent)), tick_size=tick, tick_value=tick * size, contract_size=size,
        lot_min=Decimal("0.01"), lot_max=Decimal(100), lot_step=Decimal("0.01"), margin_rate=rate,
        trading_hours=TradingHours.ALWAYS if always else TradingHours.FX_WEEK,
    )  # fmt: skip


def weekly(days: list[Bar], now: datetime) -> list[Bar]:
    weeks: dict[datetime, list[Bar]] = {}
    for b in days:
        monday = b.ts_open - timedelta(days=b.ts_open.weekday())
        weeks.setdefault(monday, []).append(b)
    return [
        Bar(ts_open=m, ts_close=m + timedelta(days=7), open=w[0].open, high=max(b.high for b in w),
            low=min(b.low for b in w), close=w[-1].close, complete=m + timedelta(days=7) <= now)
        for m, w in sorted(weeks.items())
    ]  # fmt: skip


@register("deriv")
class DerivPrices:
    name = "deriv"

    def __init__(self, *, dial: Dial = dial, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._now = now
        self._sock = JsonSocket(URL, "req_id", on_message=self._heard, ping={"ping": 1}, dial=dial)
        self._codes: dict[str, str] = {}
        self._candles = CandleStore(self._load_bars, now)
        self._specs: dict[str, SymbolSpec] = {}
        self._listeners: set[asyncio.Queue[Quote | None]] = set()

    @property
    def capabilities(self) -> frozenset[Capability]:
        return frozenset({Capability.MARKET_DATA, Capability.HISTORY, Capability.STREAMING})

    @property
    def connected(self) -> bool:
        return self._sock.open

    async def connect(self) -> None:
        if self._sock.open:
            return
        await self._sock.connect()
        rows = (await self._ask({"active_symbols": "brief"}))["active_symbols"]
        for r in rows:
            spec = spec_from(r)
            self._specs[spec.symbol], self._codes[spec.symbol] = spec, str(r["underlying_symbol"])

    async def disconnect(self) -> None:
        await self._sock.close()
        for q in self._listeners:
            q.put_nowait(None)

    async def _ask(self, msg: dict[str, Any]) -> dict[str, Any]:
        r = await self._sock.request(msg)
        err = r.get("error")
        if err:
            code, text = str(err.get("code")), str(err.get("message"))
            if code == "MarketIsClosed":
                raise MarketClosed(text)
            if "RateLimit" in code:
                raise RateLimited(text, retry_after=6)
            if code in ("InvalidSymbol", "InputValidationFailed"):
                raise NotFound(text)
            raise UnknownError(text)
        return r

    def _code(self, symbol: str) -> str:
        if symbol not in self._codes:
            raise NotFound(f"Deriv has no market called {symbol}")
        return self._codes[symbol]

    # ---------------------------------------------------------------- prices

    async def list_symbols(self) -> list[SymbolSpec]:
        return list(self._specs.values())

    async def get_bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        self._code(symbol)
        return await self._candles.get(symbol, timeframe, start, end)

    async def _load_bars(
        self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[Bar]:
        code, now = self._code(symbol), self._now()
        if timeframe is Timeframe.W1:
            return weekly(
                await self.get_bars(symbol, Timeframe.D1, start - timedelta(days=start.weekday()), end), now
            )
        step = timeframe.seconds
        lo, hi = int(start.timestamp()), int(min(end, now).timestamp())
        found: dict[int, dict[str, Any]] = {}
        while lo < hi:
            # the answer holds the NEWEST candles of the range, so ask from the end backwards
            r = await self._ask({"ticks_history": code, "style": "candles", "granularity": step,
                                 "start": lo, "end": str(hi), "count": PAGE})  # fmt: skip
            # a first candle cut off at ``start`` is not aligned: leave it out
            got = {int(c["epoch"]): c for c in r.get("candles", []) if int(c["epoch"]) % step == 0}
            fresh = [e for e in got if e not in found]
            found |= got
            if len(got) < PAGE - 1 or not fresh:
                break
            hi = min(fresh) - 1
        out = []
        for epoch, c in sorted(found.items()):
            opened = datetime.fromtimestamp(epoch, UTC)
            if not (start <= opened < end):
                continue
            o, h, low, cl = (Decimal(str(c[k])) for k in ("open", "high", "low", "close"))
            out.append(Bar(ts_open=opened, ts_close=opened + timeframe.delta, open=o, high=max(h, o, cl),
                           low=min(low, o, cl), close=cl, complete=opened + timeframe.delta <= now))  # fmt: skip
        return out

    async def quote(self, symbol: str) -> Quote:
        code = self._code(symbol)
        try:
            q = self._quote((await self._ask({"ticks": code}))["tick"])
        except MarketClosed:
            return await self._last_price(symbol)
        if q is None:
            raise MarketClosed(f"no price for {symbol}")
        return q

    async def _last_price(self, symbol: str) -> Quote:
        """The market is closed: its last price, with its own (old) time, so nothing takes it for a live one."""
        now = self._now()
        bars = await self.get_bars(symbol, Timeframe.H1, now - timedelta(days=5), now)
        if not bars:
            raise MarketClosed(f"{symbol} is closed")
        return Quote(symbol=symbol, ts=min(bars[-1].ts_close, now), bid=bars[-1].close, ask=bars[-1].close)

    def _quote(self, tick: dict[str, Any]) -> Quote | None:
        name = name_of(str(tick.get("symbol")))
        mid = tick.get("quote")
        bid, ask = tick.get("bid") or mid, tick.get("ask") or mid
        if name not in self._specs or not bid or not ask:
            return None
        b, a = Decimal(str(bid)), Decimal(str(ask))
        # Deriv's clock can run a moment ahead of this PC's
        ts = min(datetime.fromtimestamp(int(tick["epoch"]), UTC), self._now())
        return Quote(symbol=name, ts=ts, bid=b, ask=max(a, b))

    def _heard(self, msg: dict[str, Any]) -> None:
        if msg.get("msg_type") != "tick" or not msg.get("tick") or "subscription" not in msg:
            return
        q = self._quote(msg["tick"])
        if q is not None:
            for listener in self._listeners:
                listener.put_nowait(q)

    async def stream_quotes(self, symbols: Sequence[str]) -> AsyncIterator[Quote]:
        """Every price change. Ends with ``ConnectionLost`` when the line drops."""
        queue: asyncio.Queue[Quote | None] = asyncio.Queue()
        self._listeners.add(queue)
        try:
            await self._sock.send({"forget_all": "ticks"})
            for s in symbols:  # one by one: a closed market must not stop the others
                await self._sock.send(
                    {"ticks": self._code(s), "subscribe": 1, "req_id": self._sock.next_id()}
                )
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

    # ---------------------------------------------------------------- no account here

    def _none(self) -> NoReturn:
        raise PermissionDenied("This is a price connection only: it has no account and cannot trade.")

    async def account(self) -> AccountState:
        self._none()

    async def positions(self) -> list[Position]:
        return []

    async def orders(self) -> list[Order]:
        return []

    async def history(self, start: datetime, end: datetime) -> list[Deal]:
        return []

    async def place(self, intent: OrderIntent) -> OrderAck:
        self._none()

    async def modify(
        self, target_id: str, *, stop_loss: Decimal | None = None, take_profit: Decimal | None = None
    ) -> OrderAck:
        self._none()

    async def cancel(self, order_id: str) -> OrderAck:
        self._none()

    async def close(
        self, position_id: str, lots: Decimal | None = None, *, client_order_id: str | None = None
    ) -> OrderAck:
        self._none()
