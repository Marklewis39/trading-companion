"""Crypto exchange connector via ccxt (task T05): Binance, Bybit and 100+ others; spot and USDT perpetuals.

One connector instance = one exchange account of ONE market type ("spot" or "swap"). Use two instances to
work with spot and perpetuals on the same exchange.

Safety rules built in:
- API keys that can WITHDRAW are refused (checked on Binance and Bybit). On exchanges where this cannot
  be checked, trading needs ``allow_unverified_keys=True``.
- Real-money accounts are read-only unless ``allow_live=True`` (set only by the execution engine, T17,
  after the user grants permission). Testnets can trade.
- Perpetuals always use ISOLATED margin; the stop must sit well inside the liquidation price.
- Every entry gets a server-side protective stop right after it fills. If the exchange refuses the stop,
  the new position is closed immediately.
- Orders below the exchange's minimum order value are refused with a plain message.
- clientOrderId makes sending idempotent; after a timeout the order is looked up before anything is resent.

Simplifications (v1): spot take-profits are app-managed (one exchange order can lock the coins, and that is
the stop); stops for pending entries are placed when the app notices the fill (``sync_protection``).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

import ccxt.async_support as ccxt_async
from pydantic import Field

from app.connectors.base import Capability
from app.connectors.errors import (
    ConnectionLost,
    ConnectorError,
    MarketClosed,
    NotFound,
    PermissionDenied,
    RateLimited,
    UnknownError,
)
from app.connectors.reconnect import call_with_reconnect
from app.connectors.registry import register
from app.domain import (
    AccountState,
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
    floor_to_step,
    lots_valid,
    price_round,
)
from app.domain.base import DomainModel
from app.domain.derivatives import liquidation_buffer_error
from app.domain.money import uuid7
from app.domain.validation import pending_price_error, stops_error

from . import mapping as mp

TIMEFRAMES: dict[Timeframe, str] = {
    Timeframe.M1: "1m",
    Timeframe.M5: "5m",
    Timeframe.M15: "15m",
    Timeframe.M30: "30m",
    Timeframe.H1: "1h",
    Timeframe.H4: "4h",
    Timeframe.D1: "1d",
    Timeframe.W1: "1w",
}


class CryptoSettings(DomainModel):
    exchange: str = "binance"
    market_type: Literal["spot", "swap"] = "spot"
    testnet: bool = False
    quote_currency: str = "USDT"
    leverage: int = Field(default=2, ge=1, le=20, description="Perpetuals; margin is always isolated")
    allow_live: bool = False
    allow_unverified_keys: bool = False
    require_stop_loss: bool = True
    read_only: bool = False
    websocket: bool = True
    poll_interval_s: float = Field(default=2.0, gt=0)
    watch_symbols: list[str] = Field(default_factory=list, description="Also scanned for orders/fills")


class FundingInfo(DomainModel):
    symbol: str
    rate: Decimal
    next_time: datetime | None
    interval_hours: int


class PegStatus(DomainModel):
    usdt_in_usd: Decimal
    deviation: Decimal
    warning: bool

    @property
    def message(self) -> str:
        if not self.warning:
            return f"USDT is holding its peg (1 USDT ≈ ${self.usdt_in_usd:.4f})."
        return (
            f"Warning: USDT is trading at ${self.usdt_in_usd:.4f}, {self.deviation:.2%} away from $1. "
            "Your USDT balance is worth less (or more) in real dollars right now."
        )


@dataclass
class _Protection:
    sl: Decimal | None = None
    tp: Decimal | None = None
    order_ids: list[str] = field(default_factory=list)  # exchange orders guarding the position


@register("ccxt")
class CryptoConnector:
    name = "ccxt"

    def __init__(
        self,
        settings: CryptoSettings | None = None,
        *,
        api_key: str | None = None,
        secret: str | None = None,
        password: str | None = None,
        exchange: Any = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        self.settings = settings or CryptoSettings()
        self._credentials = {"apiKey": api_key, "secret": secret, "password": password}
        self._override = exchange
        self._now = now
        self._sleep = sleep
        self._ex: Any = None
        self._connected = False
        self._acks: dict[str, OrderAck] = {}
        self._tags: dict[str, str] = {}  # exchange clientOrderId → our client_order_id
        self._specs: dict[str, SymbolSpec] = {}
        self._protect: dict[str, _Protection] = {}  # symbol → protective orders
        self._pending: dict[str, tuple[str, _Protection]] = {}  # pending entry id → (symbol, intended stops)
        self._order_symbol: dict[str, str] = {}
        self._spot_cost: dict[str, tuple[Decimal, Decimal]] = {}  # symbol → (lots, average price)
        self._prepared: set[str] = set()
        self._touched: set[str] = set(self.settings.watch_symbols)
        self.has_keys = bool(api_key)
        self.key_permissions: mp.KeyPermissions | None = None

    # ------------------------------------------------------------------ lifecycle

    @property
    def is_perp(self) -> bool:
        return self.settings.market_type == "swap"

    @property
    def is_demo(self) -> bool:
        return self.has_keys and self.settings.testnet

    @property
    def is_real(self) -> bool:
        return self.has_keys and not self.settings.testnet

    @property
    def capabilities(self) -> frozenset[Capability]:
        caps = {Capability.MARKET_DATA, Capability.HISTORY, Capability.STREAMING}
        if self.has_keys:
            caps.add(Capability.ACCOUNT_HISTORY)
            if not self.settings.read_only:
                caps |= {
                    Capability.TRADING,
                    Capability.NETTING,
                    Capability.MODIFY_SLTP,
                    Capability.PARTIAL_CLOSE,
                }
        return frozenset(caps)

    @property
    def connected(self) -> bool:
        return self._connected

    async def connect(self) -> None:
        if self._connected:
            return
        self._ex = self._override if self._override is not None else self._build_exchange()
        try:
            await self._ex.load_markets()
            if self.has_keys and not self.settings.testnet:
                self.key_permissions = await mp.check_key_permissions(self._ex)
        except ConnectorError:
            await self._close_exchange()
            raise
        except Exception as e:
            await self._close_exchange()
            mp.raise_connector_error(e)
        perms = self.key_permissions
        if perms is not None and perms.withdraw:
            await self._close_exchange()
            raise PermissionDenied(
                "This API key is allowed to WITHDRAW funds. For your safety the bot refuses it. Create a new "
                "key with trading only (withdrawals switched off) and, if you can, restrict it to your IP address."
            )
        self._connected = True

    def _build_exchange(self) -> Any:
        s = self.settings
        module: Any = ccxt_async
        if s.websocket:
            try:
                import ccxt.pro as pro

                if hasattr(pro, s.exchange):
                    module = pro
            except ImportError:  # pragma: no cover
                pass
        cls = getattr(module, s.exchange, None)
        if cls is None:
            raise NotFound(f"ccxt does not support the exchange '{s.exchange}'")
        config: dict[str, Any] = {k: v for k, v in self._credentials.items() if v}
        config |= {"enableRateLimit": True, "options": {"defaultType": s.market_type}}
        ex = cls(config)
        if s.testnet:
            try:
                ex.set_sandbox_mode(True)
            except Exception:
                try:
                    ex.enable_demo_trading(True)
                except Exception as e:
                    raise UnknownError(f"{s.exchange} has no testnet in ccxt") from e
        return ex

    async def disconnect(self) -> None:
        await self._close_exchange()
        self._connected = False

    async def _close_exchange(self) -> None:
        if self._ex is not None and hasattr(self._ex, "close"):
            with contextlib.suppress(Exception):
                await self._ex.close()

    async def _api(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Call ccxt; network/rate-limit/auth problems become ConnectorErrors (raised)."""
        if self._ex is None:
            raise ConnectionLost("not connected to the exchange")
        try:
            return await getattr(self._ex, method)(*args, **kwargs)
        except ccxt_async.BaseError as e:
            mp.raise_connector_error(e)

    # ------------------------------------------------------------------ market data

    def _market(self, symbol: str) -> dict[str, Any]:
        market = (self._ex.markets or {}).get(symbol) if self._ex is not None else None
        if market is None:
            raise NotFound(f"{self.settings.exchange} does not list {symbol}")
        wanted = "swap" if self.is_perp else "spot"
        if not market.get(wanted):
            raise NotFound(f"{symbol} is not a {wanted} market; use a '{wanted}' connector for it")
        return dict(market)

    async def spec(self, symbol: str) -> SymbolSpec:
        if symbol not in self._specs:
            try:
                self._specs[symbol] = mp.market_spec(
                    self._market(symbol), int(self._ex.precisionMode), leverage=self.settings.leverage
                )
            except ValueError as e:
                raise NotFound(str(e)) from e
        return self._specs[symbol]

    async def list_symbols(self) -> list[SymbolSpec]:
        """Active markets of this type quoted in the chosen currency (e.g. all */USDT spot pairs)."""
        out = []
        for symbol, market in (self._ex.markets or {}).items():
            kind_ok = market.get("swap") if self.is_perp else market.get("spot")
            settle = market.get("settle") if self.is_perp else market.get("quote")
            if kind_ok and market.get("active", True) is not False and settle == self.settings.quote_currency:
                try:
                    out.append(await self.spec(symbol))
                except NotFound:
                    continue
        return out

    async def get_bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        spec = await self.spec(symbol)
        tf = TIMEFRAMES[timeframe]
        step_ms = timeframe.seconds * 1000
        end_ms = int(end.timestamp() * 1000)
        now_ms = int(self._now().timestamp() * 1000)
        since = int(start.timestamp() * 1000)
        bars: list[Bar] = []
        while since < end_ms:
            rows = await call_with_reconnect(
                functools.partial(self._api, "fetch_ohlcv", symbol, tf, since, 1000),
                self._noop,
                sleep=self._sleep,
            )
            if not rows:
                break
            last = since
            for r in rows:
                ts_ms = int(r[0])
                last = max(last, ts_ms)
                if ts_ms < since or ts_ms >= end_ms or ts_ms + step_ms > now_ms:
                    continue
                bar = self._bar(r, timeframe, spec)
                if bar is not None:
                    bars.append(bar)
            if last + step_ms <= since:
                break
            since = last + step_ms
            if since > now_ms:
                break
        return bars

    async def _noop(self) -> None:
        return None

    def _bar(self, r: Sequence[Any], timeframe: Timeframe, spec: SymbolSpec) -> Bar | None:
        ts = datetime.fromtimestamp(int(r[0]) / 1000, UTC)
        try:
            return Bar(
                ts_open=ts,
                ts_close=ts + timeframe.delta,
                open=price_round(mp.dec(r[1]), spec.tick_size),
                high=price_round(mp.dec(r[2]), spec.tick_size),
                low=price_round(mp.dec(r[3]), spec.tick_size),
                close=price_round(mp.dec(r[4]), spec.tick_size),
                real_volume=mp.dec(r[5]) if r[5] is not None else None,
            )
        except ValueError:
            return None

    async def quote(self, symbol: str) -> Quote:
        spec = await self.spec(symbol)
        t = await self._api("fetch_ticker", symbol)
        bid, ask = t.get("bid"), t.get("ask")
        if not bid or not ask:
            book = await self._api("fetch_order_book", symbol, 5)
            if not book.get("bids") or not book.get("asks"):
                raise MarketClosed(f"no prices for {symbol} right now")
            bid, ask = book["bids"][0][0], book["asks"][0][0]
        ts = datetime.fromtimestamp(t["timestamp"] / 1000, UTC) if t.get("timestamp") else self._now()
        b = price_round(mp.dec(bid), spec.tick_size)
        a = price_round(mp.dec(ask), spec.tick_size)
        return Quote(symbol=symbol, ts=ts, bid=b, ask=max(a, b))

    async def stream_quotes(self, symbols: Sequence[str]) -> AsyncIterator[Quote]:
        """WebSocket tickers where ccxt.pro supports them, otherwise polling."""
        use_ws = self.settings.websocket and bool((getattr(self._ex, "has", {}) or {}).get("watchTickers"))
        while True:
            if use_ws:
                try:
                    tickers = await self._ex.watch_tickers(list(symbols))
                    for symbol in tickers:
                        if symbol in symbols:
                            yield await self._quote_from_ticker(symbol, tickers[symbol])
                    continue
                except Exception:
                    use_ws = False  # fall back to REST polling for the rest of the session
            for symbol in symbols:
                yield await self.quote(symbol)
            await self._sleep(self.settings.poll_interval_s)

    async def _quote_from_ticker(self, symbol: str, t: dict[str, Any]) -> Quote:
        if not t.get("bid") or not t.get("ask"):
            return await self.quote(symbol)
        spec = await self.spec(symbol)
        ts = datetime.fromtimestamp(t["timestamp"] / 1000, UTC) if t.get("timestamp") else self._now()
        b, a = price_round(mp.dec(t["bid"]), spec.tick_size), price_round(mp.dec(t["ask"]), spec.tick_size)
        return Quote(symbol=symbol, ts=ts, bid=b, ask=max(a, b))

    # ------------------------------------------------------------------ derived data (T07/T27)

    async def funding(self, symbol: str) -> FundingInfo:
        r = await self._api("fetch_funding_rate", symbol)
        nxt = r.get("fundingTimestamp") or r.get("nextFundingTimestamp")
        interval = str(r.get("interval") or "8h").rstrip("h")
        return FundingInfo(
            symbol=symbol,
            rate=mp.dec(r.get("fundingRate") or 0),
            next_time=datetime.fromtimestamp(nxt / 1000, UTC) if nxt else None,
            interval_hours=int(interval) if interval.isdigit() else 8,
        )

    async def funding_rate_history(self, symbol: str, since: datetime) -> list[tuple[datetime, Decimal]]:
        rows = await self._api("fetch_funding_rate_history", symbol, int(since.timestamp() * 1000))
        return [
            (datetime.fromtimestamp(r["timestamp"] / 1000, UTC), mp.dec(r["fundingRate"])) for r in rows or []
        ]

    async def open_interest(self, symbol: str) -> Decimal | None:
        if not (getattr(self._ex, "has", {}) or {}).get("fetchOpenInterest"):
            return None
        r = await self._api("fetch_open_interest", symbol)
        value = r.get("openInterestAmount") or r.get("openInterestValue")
        return mp.dec(value) if value is not None else None

    async def stablecoin_peg(self) -> PegStatus:
        """USDT price in dollars, read from the USDC/USDT market. Warns when it is > 0.5% off $1."""
        t = await self._api("fetch_ticker", "USDC/USDT")
        price = mp.dec(t.get("last") or t.get("bid"))
        usdt = (Decimal(1) / price).quantize(Decimal("0.0001"))
        deviation = abs(usdt - 1)
        return PegStatus(usdt_in_usd=usdt, deviation=deviation, warning=deviation > Decimal("0.005"))

    # ------------------------------------------------------------------ account

    async def account(self) -> AccountState:
        q = self.settings.quote_currency
        bal = await self._api("fetch_balance")
        total = bal.get("total") or {}
        used = bal.get("used") or {}
        cash = mp.dec(total.get(q) or 0)
        if self.is_perp:
            unrealized = sum(
                (mp.dec(p.get("unrealizedPnl") or 0) for p in await self._api("fetch_positions") or []),
                Decimal(0),
            )
            equity, margin = cash + unrealized, mp.dec(used.get(q) or 0)
        else:
            equity, margin = cash + await self._holdings_value(total), Decimal(0)
        suffix = ":testnet" if self.settings.testnet else ""
        return AccountState(
            account_id=f"{self.settings.exchange}:{self.settings.market_type}{suffix}",
            currency=q,
            balance=cash,
            equity=equity,
            margin_used=margin,
            leverage=Decimal(self.settings.leverage) if self.is_perp else None,
            trade_allowed=Capability.TRADING in self.capabilities,
            as_of=self._now(),
        )

    async def _holdings_value(self, total: dict[str, Any]) -> Decimal:
        value = Decimal(0)
        for ccy, amount in total.items():
            symbol = f"{ccy}/{self.settings.quote_currency}"
            if ccy == self.settings.quote_currency or not amount or symbol not in (self._ex.markets or {}):
                continue
            try:
                value += mp.dec(amount) * (await self.quote(symbol)).bid
            except (MarketClosed, NotFound):
                continue
        return value

    async def positions(self) -> list[Position]:
        await self.sync_protection()
        now = self._now()
        out: list[Position] = []
        if self.is_perp:
            for p in await self._api("fetch_positions") or []:
                contracts = mp.dec(p.get("contracts") or 0)
                if contracts <= 0:
                    continue
                symbol = str(p["symbol"])
                prot = self._protect.get(symbol, _Protection())
                ts = p.get("timestamp")
                out.append(
                    Position(
                        id=symbol,
                        symbol=symbol,
                        side=Side.BUY if p.get("side") == "long" else Side.SELL,
                        lots=contracts,
                        open_price=mp.dec(p.get("entryPrice") or 0),
                        open_time=datetime.fromtimestamp(ts / 1000, UTC) if ts else now,
                        stop_loss=prot.sl,
                        take_profit=prot.tp,
                        origin="app" if symbol in self._protect else "exchange",
                    )
                )
            return out
        bal = await self._api("fetch_balance")
        for ccy, amount in (bal.get("total") or {}).items():
            symbol = f"{ccy}/{self.settings.quote_currency}"
            if ccy == self.settings.quote_currency or not amount or symbol not in (self._ex.markets or {}):
                continue
            try:
                spec = await self.spec(symbol)
            except NotFound:
                continue
            lots = floor_to_step(mp.dec(amount), spec.lot_step)
            if lots < spec.lot_min:
                continue  # dust
            cost = self._spot_cost.get(symbol)
            prot = self._protect.get(symbol, _Protection())
            out.append(
                Position(
                    id=symbol,
                    symbol=symbol,
                    side=Side.BUY,
                    lots=lots,
                    open_price=cost[1] if cost else (await self.quote(symbol)).bid,
                    open_time=now,
                    stop_loss=prot.sl,
                    take_profit=prot.tp,
                    origin="app" if cost else "wallet",
                )
            )
        return out

    async def _position_size(self, symbol: str) -> tuple[Side, Decimal] | None:
        for p in await self.positions():
            if p.symbol == symbol:
                return p.side, p.lots
        return None

    async def orders(self) -> list[Order]:
        protective = {oid for prot in self._protect.values() for oid in prot.order_ids}
        out = []
        for symbol in sorted(self._touched):
            for o in await self._api("fetch_open_orders", symbol) or []:
                oid = str(o["id"])
                if oid in protective:
                    continue
                order = self._order_from(o)
                if order is not None:
                    out.append(order)
        return out

    def _order_from(self, o: dict[str, Any]) -> Order | None:
        kind = OrderType.STOP if o.get("triggerPrice") or o.get("stopPrice") else OrderType.LIMIT
        price = o.get("triggerPrice") or o.get("stopPrice") or o.get("price")
        if not price:
            return None
        oid = str(o["id"])
        intended = self._pending.get(oid, ("", _Protection()))[1]
        tag = str(o.get("clientOrderId") or "")
        ts = o.get("timestamp")
        return Order(
            id=oid,
            client_order_id=self._tags.get(tag, tag),
            symbol=str(o["symbol"]),
            side=Side.BUY if o.get("side") == "buy" else Side.SELL,
            type=kind,
            lots=mp.dec(o.get("remaining") if o.get("remaining") is not None else o.get("amount")),
            price=mp.dec(price),
            stop_loss=intended.sl,
            take_profit=intended.tp,
            status=OrderStatus.WORKING,
            created_at=datetime.fromtimestamp(ts / 1000, UTC) if ts else self._now(),
            origin="app" if tag in self._tags else "exchange",
        )

    async def history(self, start: datetime, end: datetime) -> list[Deal]:
        since = int(start.timestamp() * 1000)
        protective_reason = {
            oid: (CloseReason.STOP_LOSS if i == 0 else CloseReason.TAKE_PROFIT)
            for prot in self._protect.values()
            for i, oid in enumerate(prot.order_ids)
        }
        deals: list[Deal] = []
        for symbol in sorted(self._touched):
            for t in await self._api("fetch_my_trades", symbol, since) or []:
                deal = self._deal_from(t, protective_reason)
                if deal is not None and start <= deal.time <= end:
                    deals.append(deal)
            if self.is_perp and (getattr(self._ex, "has", {}) or {}).get("fetchFundingHistory"):
                for f in await self._api("fetch_funding_history", symbol, since) or []:
                    at = datetime.fromtimestamp(f["timestamp"] / 1000, UTC)
                    if start <= at <= end:
                        deals.append(
                            Deal(
                                id=str(f.get("id") or f"funding-{symbol}-{f['timestamp']}"),
                                symbol=symbol,
                                kind=DealKind.FUNDING,
                                time=at,
                                position_id=symbol,
                                swap=mp.dec(f.get("amount") or 0),
                            )
                        )
        return sorted(deals, key=lambda d: d.time)

    def _deal_from(self, t: dict[str, Any], reasons: dict[str, CloseReason]) -> Deal | None:
        side = Side.BUY if t.get("side") == "buy" else Side.SELL
        info = t.get("info") or {}
        realized = mp.dec(info.get("realizedPnl") or info.get("closedPnl") or 0)
        if self.is_perp:
            is_exit = realized != 0 or bool(t.get("reduceOnly")) or mp.dec(info.get("closedSize") or 0) > 0
        else:
            is_exit = side is Side.SELL
        fee = t.get("fee") or {}
        commission = (
            -mp.dec(fee.get("cost") or 0)
            if fee.get("currency") == self.settings.quote_currency
            else Decimal(0)
        )
        order_id = str(t.get("order") or "")
        return Deal(
            id=str(t.get("id")),
            symbol=str(t["symbol"]),
            kind=DealKind.EXIT if is_exit else DealKind.ENTRY,
            time=datetime.fromtimestamp(int(t["timestamp"]) / 1000, UTC),
            position_id=str(t["symbol"]),
            order_id=order_id or None,
            side=side,
            lots=mp.dec(t.get("amount") or 0),
            price=mp.dec(t.get("price") or 0),
            profit=realized,
            commission=commission,
            reason=reasons.get(order_id, CloseReason.MANUAL) if is_exit else None,
        )

    # ------------------------------------------------------------------ trading

    def _guard(self, coid: str) -> OrderAck | None:
        s = self.settings
        if not self.has_keys:
            return _reject(
                coid, ErrorCode.PERMISSION_DENIED, "Add a trade-only API key to let the bot trade."
            )
        if s.read_only:
            return _reject(coid, ErrorCode.PERMISSION_DENIED, "Connected in read-only mode.")
        if not s.testnet and not s.allow_live:
            return _reject(
                coid,
                ErrorCode.PERMISSION_DENIED,
                "This is a REAL-money exchange account. The bot does not trade it until you switch on live "
                "trading in Settings and confirm the risk.",
            )
        perms = self.key_permissions
        if not s.testnet and (perms is None or not perms.verified) and not s.allow_unverified_keys:
            return _reject(
                coid,
                ErrorCode.PERMISSION_DENIED,
                f"The bot cannot check whether this {s.exchange} key can withdraw funds. Confirm in Settings that "
                "withdrawals are switched off for the key.",
            )
        return None

    async def place(self, intent: OrderIntent) -> OrderAck:
        coid = intent.client_order_id
        if coid in self._acks:
            return self._acks[coid].model_copy(update={"duplicate": True})
        ack = await self._place_new(intent)
        self._acks[coid] = ack
        return ack

    async def _place_new(self, intent: OrderIntent) -> OrderAck:
        coid = intent.client_order_id
        try:
            spec = await self.spec(intent.symbol)
        except NotFound as e:
            return _reject(coid, ErrorCode.NOT_FOUND, str(e))
        if not lots_valid(spec, intent.lots):
            return _reject(
                coid,
                ErrorCode.INVALID_VOLUME,
                f"{intent.lots} is not an allowed size (min {spec.lot_min}, step {spec.lot_step}, max {spec.lot_max})",
            )
        if self.settings.require_stop_loss and intent.stop_loss is None:
            return _reject(coid, ErrorCode.INVALID_STOPS, "Every order needs a stop loss.")
        guard = self._guard(coid)
        if guard is not None:
            return guard
        try:
            q = await self.quote(spec.symbol)
        except MarketClosed as e:
            return _reject(coid, ErrorCode.MARKET_CLOSED, str(e))

        pending = intent.type is not OrderType.MARKET
        if pending:
            assert intent.price is not None
            entry = price_round(intent.price, spec.tick_size)
            err = pending_price_error(intent.side, intent.type, entry, q)
            if err:
                return _reject(coid, ErrorCode.INVALID_ORDER, err)
            ref = entry
        else:
            entry = q.ask if intent.side is Side.BUY else q.bid
            ref = q.bid if intent.side is Side.BUY else q.ask
        notional = intent.lots * spec.contract_size * entry
        if spec.min_notional and notional < spec.min_notional:
            return _reject(
                coid,
                ErrorCode.INVALID_VOLUME,
                f"The smallest order on {spec.symbol} is worth about {spec.min_notional} {spec.quote}; "
                f"this one is worth {notional:.2f}.",
            )
        sl = price_round(intent.stop_loss, spec.tick_size) if intent.stop_loss is not None else None
        tp = price_round(intent.take_profit, spec.tick_size) if intent.take_profit is not None else None
        err = stops_error(spec, intent.side, ref, sl, tp)
        if err:
            return _reject(coid, ErrorCode.INVALID_STOPS, err)
        if self.is_perp and sl is not None:
            err = liquidation_buffer_error(intent.side, entry, sl, Decimal(self.settings.leverage))
            if err:
                return _reject(coid, ErrorCode.INVALID_STOPS, err)
        if not self.is_perp and intent.side is Side.SELL:
            held = await self._free(spec.base)
            if held < intent.lots:
                return _reject(
                    coid,
                    ErrorCode.INVALID_ORDER,
                    f"Spot crypto cannot be sold short: you hold {held} {spec.base}. Use a perpetual to sell short.",
                )
        if self.is_perp:
            await self._prepare_perp(spec.symbol)

        tag = mp.order_tag(coid)
        self._tags[tag] = coid
        self._touched.add(spec.symbol)
        params: dict[str, Any] = {"clientOrderId": tag}
        kind = "market"
        price: float | None = None
        if intent.type is OrderType.LIMIT:
            kind, price = "limit", float(entry)
        elif intent.type is OrderType.STOP:
            params["triggerPrice"] = float(entry)
        side = "buy" if intent.side is Side.BUY else "sell"

        order = await self._send_entry(spec.symbol, kind, side, intent.lots, price, params, tag, coid)
        if isinstance(order, OrderAck):
            return order
        oid = str(order["id"])
        self._order_symbol[oid] = spec.symbol
        if pending:
            self._pending[oid] = (spec.symbol, _Protection(sl=sl, tp=tp))
            return OrderAck(client_order_id=coid, status=OrderStatus.WORKING, order_id=oid)

        filled, avg = await self._fill_info(order, spec.symbol, intent.lots, entry)
        if not self.is_perp and intent.side is Side.BUY:
            self._record_spot_buy(spec.symbol, filled, avg)
        problem = await self._protect_position(spec, intent.side, sl, tp)
        if problem is not None:
            await self._emergency_close(spec, intent.side)
            return _reject(
                coid,
                ErrorCode.INVALID_STOPS,
                f"The exchange refused the protective stop ({problem}). The new position was closed "
                "immediately for your safety.",
            )
        return OrderAck(
            client_order_id=coid,
            status=OrderStatus.FILLED,
            order_id=oid,
            position_id=spec.symbol,
            fill_price=avg,
        )

    async def _send_entry(
        self,
        symbol: str,
        kind: str,
        side: str,
        lots: Decimal,
        price: float | None,
        params: dict[str, Any],
        tag: str,
        coid: str,
    ) -> dict[str, Any] | OrderAck:
        """create_order with safe retries: rate limits retry with the SAME clientOrderId (exchanges reject
        duplicates), timeouts are resolved by looking the order up before anything is re-sent."""
        for attempt in range(4):
            try:
                return dict(await self._ex.create_order(symbol, kind, side, float(lots), price, params))
            except ccxt_async.DuplicateOrderId:
                found = await self._find_by_tag(symbol, tag)
                if found is not None:
                    return found
                return _reject(
                    coid, ErrorCode.INVALID_ORDER, "The exchange reports this order as a duplicate."
                )
            except (ccxt_async.RateLimitExceeded, ccxt_async.DDoSProtection):
                await self._sleep(2.0 * (attempt + 1))
            except ccxt_async.NetworkError as e:
                found = await self._find_by_tag(symbol, tag)
                if found is not None:
                    return found
                raise ConnectionLost(f"order status unknown ({e}); nothing was found at the exchange") from e
            except ccxt_async.BaseError as e:
                business = mp.business_error(e)
                if business is None:
                    mp.raise_connector_error(e)
                    raise  # pragma: no cover
                return _reject(coid, business[0], business[1])
        raise RateLimited("the exchange kept rate-limiting the order; nothing was sent")

    async def _find_by_tag(self, symbol: str, tag: str) -> dict[str, Any] | None:
        for method in ("fetch_open_orders", "fetch_closed_orders"):
            if not (getattr(self._ex, "has", {}) or {}).get(_camel(method), True):
                continue
            try:
                rows = await self._ex.__getattribute__(method)(symbol)
            except ccxt_async.BaseError:
                continue
            for o in rows or []:
                if str(o.get("clientOrderId") or "") == tag:
                    return dict(o)
        return None

    async def _fill_info(
        self, order: dict[str, Any], symbol: str, lots: Decimal, fallback: Decimal
    ) -> tuple[Decimal, Decimal]:
        """(filled amount, average price). Some exchanges answer before the fill is known: ask again."""
        for _ in range(3):
            if order.get("average") or (order.get("status") == "closed" and order.get("price")):
                break
            await self._sleep(0.3)
            try:
                order = dict(await self._ex.fetch_order(order["id"], symbol))
            except ccxt_async.BaseError:
                break
        avg = order.get("average") or order.get("price")
        filled = order.get("filled")
        return (mp.dec(filled) if filled else lots), (mp.dec(avg) if avg else fallback)

    def _record_spot_buy(self, symbol: str, lots: Decimal, price: Decimal) -> None:
        old_lots, old_price = self._spot_cost.get(symbol, (Decimal(0), Decimal(0)))
        total = old_lots + lots
        self._spot_cost[symbol] = (total, (old_lots * old_price + lots * price) / total)

    async def _free(self, ccy: str) -> Decimal:
        bal = await self._api("fetch_balance")
        return mp.dec((bal.get("free") or {}).get(ccy) or 0)

    async def _prepare_perp(self, symbol: str) -> None:
        """Isolated margin and the chosen leverage, once per symbol (never cross margin)."""
        if symbol in self._prepared:
            return
        for method, args in (
            ("set_margin_mode", ("isolated", symbol)),
            ("set_leverage", (self.settings.leverage, symbol)),
        ):
            try:
                await getattr(self._ex, method)(*args)
            except ccxt_async.BaseError as e:
                text = str(e).lower()
                if "no need" in text or "not modified" in text or "already" in text:
                    continue  # already set that way
                mp.raise_connector_error(e)
        self._prepared.add(symbol)

    async def _protect_position(
        self, spec: SymbolSpec, side: Side, sl: Decimal | None, tp: Decimal | None
    ) -> str | None:
        """(Re)place server-side protection for the whole position: new orders first, then cancel the old
        ones, so the position is never unprotected. Returns a problem description, or None when done."""
        symbol = spec.symbol
        old = self._protect.get(symbol, _Protection())
        size = await self._position_size(symbol)
        if size is None:
            self._protect.pop(symbol, None)
            return None
        _, lots = size
        exit_side = "sell" if side is Side.BUY else "buy"
        new = _Protection(sl=sl, tp=tp)
        try:
            if not self.is_perp:
                # Spot: only one order can hold the coins, so the exchange holds the STOP; targets are app-managed.
                for oid in old.order_ids:  # free the coins before re-placing
                    await self._cancel_quietly(oid, symbol)
                old = _Protection(sl=old.sl, tp=old.tp)
                lots = min(lots, floor_to_step(await self._free(spec.base), spec.lot_step))
            if sl is not None:
                params: dict[str, Any] = {"stopLossPrice": float(sl)}
                if self.is_perp:
                    params["reduceOnly"] = True
                o = await self._ex.create_order(symbol, "market", exit_side, float(lots), None, params)
                new.order_ids.append(str(o["id"]))
            if tp is not None and self.is_perp:
                o = await self._ex.create_order(
                    symbol,
                    "market",
                    exit_side,
                    float(lots),
                    None,
                    {"takeProfitPrice": float(tp), "reduceOnly": True},
                )
                new.order_ids.append(str(o["id"]))
        except ccxt_async.BaseError as e:
            for oid in new.order_ids:
                await self._cancel_quietly(oid, symbol)
            return str(e)[:200]
        for oid in old.order_ids:
            await self._cancel_quietly(oid, symbol)
        self._protect[symbol] = new
        return None

    async def _cancel_quietly(self, order_id: str, symbol: str) -> None:
        with contextlib.suppress(ccxt_async.BaseError):
            await self._ex.cancel_order(order_id, symbol)

    async def _emergency_close(self, spec: SymbolSpec, side: Side) -> None:
        size = await self._position_size(spec.symbol)
        if size is None:
            return
        _, lots = size
        if not self.is_perp:
            lots = min(lots, floor_to_step(await self._free(spec.base), spec.lot_step))
        params = {"reduceOnly": True} if self.is_perp else {}
        await self._ex.create_order(
            spec.symbol, "market", "sell" if side is Side.BUY else "buy", float(lots), None, params
        )
        self._spot_cost.pop(spec.symbol, None)

    async def sync_protection(self) -> None:
        """Place stops for pending entries that have filled since the last check."""
        for oid, (symbol, intended) in list(self._pending.items()):
            try:
                o = await self._ex.fetch_order(oid, symbol)
            except ccxt_async.BaseError:
                continue
            status = o.get("status")
            if status == "closed":
                del self._pending[oid]
                spec = await self.spec(symbol)
                side = Side.BUY if o.get("side") == "buy" else Side.SELL
                if not self.is_perp and side is Side.BUY:
                    self._record_spot_buy(
                        symbol, mp.dec(o.get("filled") or 0), mp.dec(o.get("average") or o.get("price"))
                    )
                if await self._protect_position(spec, side, intended.sl, intended.tp) is not None:
                    await self._emergency_close(spec, side)
            elif status in ("canceled", "cancelled", "expired", "rejected"):
                del self._pending[oid]

    async def modify(
        self, target_id: str, *, stop_loss: Decimal | None = None, take_profit: Decimal | None = None
    ) -> OrderAck:
        ref = f"modify-{target_id}"
        guard = self._guard(ref)
        if guard is not None:
            return guard
        if target_id in self._pending:
            symbol, intended = self._pending[target_id]
            self._pending[target_id] = (
                symbol,
                _Protection(
                    sl=stop_loss if stop_loss is not None else intended.sl, tp=take_profit or intended.tp
                ),
            )
            return OrderAck(client_order_id=ref, status=OrderStatus.WORKING, order_id=target_id)
        try:
            spec = await self.spec(target_id)
        except NotFound:
            return _reject(ref, ErrorCode.NOT_FOUND, f"No open position or pending order {target_id}.")
        size = await self._position_size(spec.symbol)
        if size is None:
            return _reject(ref, ErrorCode.NOT_FOUND, f"No open {spec.symbol} position.")
        side, _ = size
        prot = self._protect.get(spec.symbol, _Protection())
        sl = price_round(stop_loss, spec.tick_size) if stop_loss is not None else prot.sl
        tp = price_round(take_profit, spec.tick_size) if take_profit is not None else prot.tp
        q = await self.quote(spec.symbol)
        err = stops_error(spec, side, q.bid if side is Side.BUY else q.ask, sl, tp)
        if err:
            return _reject(ref, ErrorCode.INVALID_STOPS, err)
        problem = await self._protect_position(spec, side, sl, tp)
        if problem is not None:
            return _reject(ref, ErrorCode.INVALID_STOPS, f"The exchange refused the new stop: {problem}")
        return OrderAck(client_order_id=ref, status=OrderStatus.FILLED, position_id=spec.symbol)

    async def cancel(self, order_id: str) -> OrderAck:
        ref = f"cancel-{order_id}"
        guard = self._guard(ref)
        if guard is not None:
            return guard
        symbol = self._order_symbol.get(order_id)
        if symbol is None:
            return _reject(ref, ErrorCode.NOT_FOUND, f"No pending order {order_id} placed by the bot.")
        try:
            await self._ex.cancel_order(order_id, symbol)
        except ccxt_async.OrderNotFound:
            return _reject(ref, ErrorCode.NOT_FOUND, f"Order {order_id} is no longer open.")
        except ccxt_async.BaseError as e:
            mp.raise_connector_error(e)
        self._pending.pop(order_id, None)
        return OrderAck(client_order_id=ref, status=OrderStatus.CANCELLED, order_id=order_id)

    async def close(
        self, position_id: str, lots: Decimal | None = None, *, client_order_id: str | None = None
    ) -> OrderAck:
        if client_order_id is not None and client_order_id in self._acks:
            return self._acks[client_order_id].model_copy(update={"duplicate": True})
        coid = client_order_id or f"close-{position_id}-{uuid7()}"
        ack = await self._close_new(position_id, lots, coid)
        self._acks[coid] = ack
        return ack

    async def _close_new(self, position_id: str, lots: Decimal | None, coid: str) -> OrderAck:
        try:
            spec = await self.spec(position_id)
        except NotFound:
            return _reject(coid, ErrorCode.NOT_FOUND, f"No open position {position_id}.")
        size = await self._position_size(spec.symbol)
        if size is None:  # already closed (stop hit, or closed on the exchange): never send a close
            return _reject(coid, ErrorCode.NOT_FOUND, f"No open {spec.symbol} position.")
        guard = self._guard(coid)
        if guard is not None:
            return guard
        side, open_lots = size
        qty = open_lots if lots is None else lots
        remaining = open_lots - qty
        if qty > open_lots or not lots_valid(spec, qty) or (Decimal(0) < remaining < spec.lot_min):
            return _reject(coid, ErrorCode.INVALID_VOLUME, f"Cannot close {qty} of {open_lots}.")
        prot = self._protect.get(spec.symbol, _Protection())
        if not self.is_perp:  # the stop order holds the coins: release it first
            for oid in prot.order_ids:
                await self._cancel_quietly(oid, spec.symbol)
            self._protect[spec.symbol] = _Protection(sl=prot.sl, tp=prot.tp)
        params: dict[str, Any] = {"clientOrderId": mp.order_tag(coid)}
        if self.is_perp:
            params["reduceOnly"] = True
        exit_side = "sell" if side is Side.BUY else "buy"
        try:
            order = dict(
                await self._ex.create_order(spec.symbol, "market", exit_side, float(qty), None, params)
            )
        except ccxt_async.BaseError as e:
            if not self.is_perp and prot.sl is not None:
                await self._protect_position(spec, side, prot.sl, prot.tp)  # put the stop back
            business = mp.business_error(e)
            if business is None:
                mp.raise_connector_error(e)
                raise  # pragma: no cover
            return _reject(coid, business[0], business[1])
        q = await self.quote(spec.symbol)
        _, avg = await self._fill_info(order, spec.symbol, qty, q.bid if side is Side.BUY else q.ask)
        if remaining > 0:
            await self._protect_position(spec, side, prot.sl, prot.tp)  # resize protection
            if spec.symbol in self._spot_cost:
                self._spot_cost[spec.symbol] = (remaining, self._spot_cost[spec.symbol][1])
        else:
            for oid in self._protect.pop(spec.symbol, _Protection()).order_ids:
                await self._cancel_quietly(oid, spec.symbol)
            self._spot_cost.pop(spec.symbol, None)
        return OrderAck(
            client_order_id=coid, status=OrderStatus.FILLED, position_id=spec.symbol, fill_price=avg
        )


def _camel(method: str) -> str:
    head, *rest = method.split("_")
    return head + "".join(w.capitalize() for w in rest)


def _reject(coid: str, code: ErrorCode, message: str) -> OrderAck:
    return OrderAck(client_order_id=coid, status=OrderStatus.REJECTED, error=code, message=message)
