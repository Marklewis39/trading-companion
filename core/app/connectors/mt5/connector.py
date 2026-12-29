"""MetaTrader 5 connector (task T03), for HFM, Exness, XM, IC Markets and any other MT5 broker.

Safety rules built in:
- Real-money accounts are READ-ONLY unless ``allow_live=True``; only the execution engine (T17) sets it,
  after the user has granted permission. Demo accounts can trade.
- Orders without a stop loss are refused (``require_stop_loss``).
- A position that no longer exists is never "closed" again; outcomes come from the broker's deal history.
- After a timeout the order is looked up by its comment tag before anything is re-sent.

The MetaTrader5 package is process-global and not thread-safe, so every call runs on one dedicated
thread, and only one MT5 connection may exist per process. Several accounts at once need one worker
process each (planned with the local API, T21).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, ClassVar

from pydantic import Field

from app.connectors.base import Capability
from app.connectors.errors import AuthFailed, ConnectionLost, MarketClosed, NotFound, UnknownError
from app.connectors.registry import register
from app.copytrade.models import TraderHistory
from app.domain import (
    AccountState,
    Bar,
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
    lots_valid,
    price_round,
)
from app.domain.base import DomainModel
from app.domain.money import uuid7
from app.domain.validation import frozen_error, pending_price_error, stops_error

from . import mapping as m
from .server_time import ServerClock

_MT5_MIN = datetime(1971, 1, 1, tzinfo=UTC)
_MT5_MAX = datetime(2037, 12, 31, tzinfo=UTC)
CLOCK_CHECKS, CLOCK_WAIT_S = 5, 1.0
COPY_TICKS_ALL = -1  # the package's own constant
TICK_BATCH = 5000  # most ticks read at once; far more than any market makes between two reads
TICK_CATCH_UP = timedelta(minutes=2)


def load_mt5() -> Any:
    try:
        import MetaTrader5  # optional dependency, Windows only
    except ImportError as e:  # pragma: no cover - depends on the machine
        raise UnknownError(
            "The MetaTrader5 package is not installed. Run scripts\\setup.ps1 -WithMt5 (Windows only)."
        ) from e
    return MetaTrader5


class Mt5Settings(DomainModel):
    terminal_path: str | None = None
    login: int | None = None
    server: str | None = None
    timeout_ms: int = Field(default=60_000, ge=1000)
    portable: bool = False
    magic: int = 7_204_100
    deviation_points: int = Field(default=20, ge=0)
    require_stop_loss: bool = True
    allow_live: bool = False
    read_only: bool = False
    poll_interval_s: float = Field(default=0.5, gt=0)


class ClosedTrade(DomainModel):
    """A position's outcome taken from the broker's own deal history."""

    position_id: str
    symbol: str
    side: Side
    lots: Decimal
    open_price: Decimal
    close_price: Decimal
    opened_at: datetime
    closed_at: datetime
    net_profit: Decimal
    reason: str


@register("mt5")
class Mt5Connector:
    name = "mt5"
    product = "MetaTrader 5"  # the MT4 connector reuses this class (T04)
    trading_off = m.ALGO_TRADING_OFF
    # the terminal builds candles from the ticks it shows, so one is final as soon as a later price is there
    bar_grace = timedelta(milliseconds=100)
    _active: ClassVar[Mt5Connector | None] = None

    def __init__(
        self,
        settings: Mt5Settings | None = None,
        *,
        password: str | None = None,
        api: Any = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.settings = settings or Mt5Settings()
        self._password = password
        self._api = api
        self._mt5: Any = None
        self._now = now
        self._executor: ThreadPoolExecutor | None = None
        self._connected = False
        self._acks: dict[str, OrderAck] = {}
        self._tags: dict[str, str] = {}  # MT5 comment tag → client_order_id
        self._specs: dict[str, SymbolSpec] = {}
        self._infos: dict[str, Any] = {}
        self.account_currency = "USD"
        self.money_divisor = 1
        self.is_demo = False
        self.is_real = False
        self.hedging = True
        self.leverage = 0
        self.clock = ServerClock()

    # ------------------------------------------------------------------ lifecycle

    @property
    def capabilities(self) -> frozenset[Capability]:
        caps = {Capability.MARKET_DATA, Capability.HISTORY, Capability.STREAMING, Capability.ACCOUNT_HISTORY}
        if not self.settings.read_only:
            caps |= {Capability.TRADING, Capability.MODIFY_SLTP, Capability.PARTIAL_CLOSE}
            caps.add(Capability.HEDGING if self.hedging else Capability.NETTING)
        return frozenset(caps)

    @property
    def connected(self) -> bool:
        return self._connected

    async def connect(self) -> None:
        if self._connected:
            return
        active = Mt5Connector._active
        if active is not None and active is not self:
            raise UnknownError("Only one MT5 connection per process; use a worker process per account.")
        self._mt5 = self._api if self._api is not None else load_mt5()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mt5")
        s = self.settings
        kwargs: dict[str, Any] = {"timeout": s.timeout_ms, "portable": s.portable}
        if s.terminal_path:
            kwargs["path"] = s.terminal_path
        if s.login is not None:
            kwargs["login"] = s.login
        if self._password:
            kwargs["password"] = self._password
        if s.server:
            kwargs["server"] = s.server
        if not await self._call("initialize", **kwargs):
            code, message = await self._call("last_error")
            await self._teardown()
            if code == m.ERR_AUTH_FAILED:
                raise AuthFailed(
                    "MetaTrader 5 is open but not logged in to a trading account. Log in inside MT5 "
                    "(tick 'Save password') and try again."
                )
            raise ConnectionLost(f"Could not start or reach MetaTrader 5: {message} ({code})")
        acct = await self._call("account_info")
        if acct is None:
            await self._teardown()
            raise AuthFailed("MetaTrader 5 is not logged in to a trading account.")
        self.account_currency, self.money_divisor = m.detect_money(
            str(acct.currency), str(acct.server), str(getattr(acct, "name", ""))
        )
        self.is_demo = int(acct.trade_mode) == m.ACCOUNT_TRADE_MODE_DEMO
        self.is_real = int(acct.trade_mode) == m.ACCOUNT_TRADE_MODE_REAL
        self.hedging = int(acct.margin_mode) == m.ACCOUNT_MARGIN_MODE_HEDGING
        self.leverage = int(acct.leverage or 0)
        self.clock = await self._detect_clock()
        self._connected = True
        Mt5Connector._active = self

    async def disconnect(self) -> None:
        if self._mt5 is not None and self._executor is not None:
            await self._teardown()
        self._connected = False

    async def _teardown(self) -> None:
        try:
            await self._call("shutdown")
        finally:
            if self._executor is not None:
                self._executor.shutdown(wait=False)
            self._executor = None
            if Mt5Connector._active is self:
                Mt5Connector._active = None

    async def _call(self, fn: str, *args: Any, **kwargs: Any) -> Any:
        if self._executor is None:
            raise ConnectionLost(f"not connected to {self.product}")
        target = getattr(self._mt5, fn)

        def invoke() -> Any:
            # The MetaTrader5 package rejects order_send/order_check when it receives an (even empty)
            # keyword dict ("Unnamed arguments not allowed"), which functools.partial always passes.
            return target(*args, **kwargs) if kwargs else target(*args)

        return await asyncio.get_running_loop().run_in_executor(self._executor, invoke)

    async def _rows(self, fn: str, *args: Any, **kwargs: Any) -> Any:
        """MT5 answers an empty tuple for "none" and None for "could not look". None must never read as "none"."""
        rows = await self._call(fn, *args, **kwargs)
        if rows is None:
            raise ConnectionLost(f"{self.product} did not answer ({fn})")
        return rows

    def _server_time(self, utc: datetime) -> datetime:
        """UTC → the server-time value MT5 expects, clamped to MT5's 1970–2037 range (32-bit time)."""
        clamped = min(max(utc, _MT5_MIN), _MT5_MAX)
        return datetime.fromtimestamp(self.clock.to_server_epoch(clamped), UTC)

    async def _detect_clock(self) -> ServerClock:
        latest = await self._newest_tick()
        clock = ServerClock.detect(latest / 1000 if latest else None, self._now())
        if clock.fixed_offset is None:
            return clock
        # An unusual offset may only be an old tick (weekend, holiday). Believe it once prices are seen moving.
        for _ in range(CLOCK_CHECKS):
            await asyncio.sleep(CLOCK_WAIT_S)
            newer = await self._newest_tick()
            if newer > latest:
                return ServerClock.detect(newer / 1000, self._now())
        return ServerClock()

    async def _newest_tick(self) -> int:
        """Server time in ms of the latest price among the first 60 Market Watch symbols (0: none)."""
        symbols = await self._call("symbols_get") or ()
        latest = 0
        for info in [s for s in symbols if getattr(s, "visible", False)][:60]:
            tick = await self._call("symbol_info_tick", info.name)
            if tick is not None:
                latest = max(latest, int(getattr(tick, "time_msc", 0) or int(tick.time) * 1000))
        return latest

    # ------------------------------------------------------------------ market data

    async def spec(self, symbol: str, *, refresh: bool = False) -> SymbolSpec:
        if symbol in self._specs and not refresh:
            return self._specs[symbol]
        await self._call("symbol_select", symbol, True)
        info = await self._call("symbol_info", symbol)
        if info is None:
            raise NotFound(f"{symbol} is not offered by this broker")
        tick = await self._call("symbol_info_tick", symbol)
        margin = tick_value = None
        if tick is not None and float(tick.ask) > 0:
            margin = await self._call("order_calc_margin", m.ORDER_TYPE_BUY, symbol, 1.0, float(tick.ask))
            if hasattr(self._mt5, "order_calc_profit"):  # MetaTrader 4 has no such calculator
                ask, move = float(tick.ask), float(tick.ask) * 0.001
                profit = await self._call(
                    "order_calc_profit", m.ORDER_TYPE_BUY, symbol, m.CHECK_LOTS, ask, ask + move
                )
                tick_value = m.checked_tick_value(info, move, profit)
        spec = m.symbol_spec(
            info,
            account_ccy=self.account_currency,
            money_divisor=self.money_divisor,
            margin_one_lot=float(margin) if margin else None,
            price=float(tick.ask) if tick is not None else None,
            leverage=self.leverage,
            tick_value=tick_value,
        )
        self._specs[symbol], self._infos[symbol] = spec, info
        return spec

    async def list_symbols(self) -> list[SymbolSpec]:
        """Symbols in the user's Market Watch (the ones they care about)."""
        out = []
        for info in await self._call("symbols_get") or ():
            if getattr(info, "visible", False):
                try:
                    out.append(await self.spec(str(info.name)))
                except (ValueError, NotFound):
                    continue  # no quotes yet / disabled symbol
        return out

    async def get_bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        """Completed bars with ts_open in [start, end), UTC. The still-forming bar is dropped."""
        spec = await self.spec(symbol)
        code = m.TIMEFRAMES[timeframe]
        now = self._now()
        bars: list[Bar] = []
        chunk = timeframe.delta * 50_000
        s = start
        while s < end:
            e = min(end, s + chunk)
            rates = await self._call(
                "copy_rates_range",
                symbol,
                code,
                self._server_time(s),
                self._server_time(e),
            )
            for r in rates if rates is not None else ():
                ts = self.clock.to_utc(float(r["time"]))
                if not start <= ts < end or ts + timeframe.delta > now:
                    continue
                bar = self._bar(r, ts, timeframe, spec)
                if bar is not None:
                    bars.append(bar)
            s = e
        return bars

    async def forming_bar(self, symbol: str, timeframe: Timeframe) -> Bar | None:
        """The candle still being drawn, for display only: analysis and strategies read closed bars."""
        spec = await self.spec(symbol)
        rates = await self._call("copy_rates_from_pos", symbol, m.TIMEFRAMES[timeframe], 0, 1)
        if rates is None or not len(rates):
            return None
        ts = self.clock.to_utc(float(rates[-1]["time"]))
        bar = self._bar(rates[-1], ts, timeframe, spec)
        if bar is None or bar.ts_close <= self._now():
            return None  # the market is closed: the newest candle is finished
        return bar.model_copy(update={"complete": False})

    def _bar(self, r: Any, ts: datetime, timeframe: Timeframe, spec: SymbolSpec) -> Bar | None:
        d = spec.digits
        try:
            return Bar(
                ts_open=ts,
                ts_close=ts + timeframe.delta,
                open=m.dec(r["open"], d),
                high=m.dec(r["high"], d),
                low=m.dec(r["low"], d),
                close=m.dec(r["close"], d),
                tick_volume=int(r["tick_volume"]),
                real_volume=Decimal(int(r["real_volume"])) if int(r["real_volume"]) else None,
                spread=spec.point * int(r["spread"]),
            )
        except ValueError:
            return None  # broken broker bar (e.g. high < close); skipped, checked again in T07

    async def quote(self, symbol: str) -> Quote:
        await self.spec(symbol)
        tick = await self._call("symbol_info_tick", symbol)
        if tick is None or float(tick.bid) <= 0 or float(tick.ask) <= 0:
            raise MarketClosed(f"no price for {symbol} right now")
        d = self._specs[symbol].digits
        bid, ask = m.dec(tick.bid, d), m.dec(tick.ask, d)
        return Quote(symbol=symbol, ts=m._time(tick, self.clock), bid=bid, ask=max(ask, bid))

    async def ticks_since(self, symbol: str, after: Quote) -> list[Quote]:
        """Every price change the terminal recorded after ``after``, oldest first, with the broker's own
        millisecond times. MT5 keeps ticks between our reads, so a fast spike is not missed."""
        now = await self.quote(symbol)
        if now.ts <= after.ts:
            return []
        if now.ts - after.ts > TICK_CATCH_UP:
            return [now]  # first read after a long gap (PC asleep): start again from the current price
        rows = await self._call(
            "copy_ticks_from", symbol, self._server_time(after.ts), TICK_BATCH, COPY_TICKS_ALL
        )
        d = self._specs[symbol].digits
        out: list[Quote] = []
        for r in rows if rows is not None else ():
            ts = self.clock.to_utc(int(r["time_msc"]) / 1000)
            if not after.ts < ts <= now.ts or float(r["bid"]) <= 0 or float(r["ask"]) <= 0:
                continue
            bid, ask = m.dec(r["bid"], d), m.dec(r["ask"], d)
            out.append(Quote(symbol=symbol, ts=ts, bid=bid, ask=max(ask, bid)))
        if not out or out[-1].ts < now.ts:  # the newest price always arrives, even if the tick store lags
            out.append(now)
        return out

    async def stream_quotes(self, symbols: Sequence[str]) -> AsyncIterator[Quote]:
        last: dict[str, int] = {}
        while True:
            for symbol in symbols:
                tick = await self._call("symbol_info_tick", symbol)
                stamp = int(getattr(tick, "time_msc", 0)) if tick is not None else 0
                if stamp and stamp != last.get(symbol):
                    last[symbol] = stamp
                    yield await self.quote(symbol)
            await asyncio.sleep(self.settings.poll_interval_s)

    async def stream_bars(self, symbol: str, timeframe: Timeframe) -> AsyncIterator[Bar]:
        """Yields each bar once it has closed (polls the last two bars)."""
        spec = await self.spec(symbol)
        code = m.TIMEFRAMES[timeframe]
        current: float | None = None
        while True:
            rates = await self._call("copy_rates_from_pos", symbol, code, 0, 2)
            if rates is not None and len(rates) == 2:
                forming = float(rates[1]["time"])
                if current is not None and forming != current:
                    done = rates[0]
                    bar = self._bar(done, self.clock.to_utc(float(done["time"])), timeframe, spec)
                    if bar is not None:
                        yield bar
                current = forming
            await asyncio.sleep(max(1.0, self.settings.poll_interval_s))

    # ------------------------------------------------------------------ account

    async def account(self) -> AccountState:
        a = await self._call("account_info")
        if a is None:
            raise ConnectionLost(f"lost the {self.product} account connection")
        self.is_real = int(a.trade_mode) == m.ACCOUNT_TRADE_MODE_REAL
        self.is_demo = int(a.trade_mode) == m.ACCOUNT_TRADE_MODE_DEMO
        term = await self._call("terminal_info")
        div = self.money_divisor
        return AccountState(
            account_id=f"{a.server}:{a.login}",
            currency=self.account_currency,
            balance=m.money(a.balance, div),
            equity=m.money(a.equity, div),
            margin_used=m.money(a.margin, div),
            leverage=Decimal(int(a.leverage)) if a.leverage else None,
            is_cent=div != 1,
            trade_allowed=bool(
                a.trade_allowed and a.trade_expert and term is not None and term.trade_allowed
            ),
            as_of=self._now(),
        )

    async def positions(self) -> list[Position]:
        out = []
        for p in await self._rows("positions_get"):
            spec = await self.spec(str(p.symbol))
            coid = self._tags.get(str(getattr(p, "comment", "")), "")
            out.append(m.position_from(p, self.clock, spec.digits, self.money_divisor, coid))
        return out

    async def orders(self) -> list[Order]:
        out = []
        for o in await self._rows("orders_get"):
            spec = await self.spec(str(o.symbol))
            order = m.order_from(
                o, self.clock, spec.digits, self._tags.get(str(getattr(o, "comment", "")), "")
            )
            if order is not None:
                out.append(order)
        return out

    async def history(self, start: datetime, end: datetime) -> list[Deal]:
        raw = await self._rows(
            "history_deals_get",
            self._server_time(start - timedelta(days=1)),
            self._server_time(end + timedelta(days=1)),
        )
        out = []
        for d in raw:
            digits = (await self.spec(str(d.symbol))).digits if d.symbol else 2
            deal = m.deal_from(d, self.clock, digits, self.money_divisor)
            if deal is not None and start <= deal.time <= end:
                out.append(deal)
        return out

    async def track_record(self) -> TraderHistory:
        """The whole history of the account open in MetaTrader (T18). Read-only: an investor password is enough."""
        now = self._now()
        span = (self._server_time(_MT5_MIN), self._server_time(now + timedelta(days=1)))
        deals = await self._call("history_deals_get", *span)
        orders = await self._call("history_orders_get", *span)
        positions = await self._call("positions_get")
        acct = await self.account()
        trades, flows, unpaired = m.track_record(deals, orders, positions, self.clock, self.money_divisor)
        known = sum(f.amount for f in flows) + sum(t.net for t in trades if t.closed is not None)
        start = float(acct.balance) - known
        notes = ["MT5 keeps the stop-loss a trade was opened with, not one added later."]
        if unpaired:
            notes.append(
                f"{unpaired} trade(s) were left out because the broker's history no longer has both ends."
            )
        return TraderHistory(source="mt5_account", currency=acct.currency, trades=trades, flows=flows,
                             start_balance=round(start, 2) if start > 0.01 else 0.0, notes=notes)  # fmt: skip

    async def position_outcome(self, position_id: str) -> ClosedTrade | None:
        """Exit price, net P&L and reason of a closed position, from broker deals (never from candles)."""
        raw = await self._call("history_deals_get", position=int(position_id))
        if not raw:
            return None
        spec = await self.spec(str(raw[0].symbol))
        deals = [d for d in (m.deal_from(r, self.clock, spec.digits, self.money_divisor) for r in raw) if d]
        entries = [d for d in deals if d.kind is DealKind.ENTRY]
        exits = [d for d in deals if d.kind is DealKind.EXIT]
        if not entries or not exits:
            return None  # still open
        closed = sum((d.lots for d in exits), Decimal(0))
        opened = sum((d.lots for d in entries), Decimal(0))
        if closed < opened:
            return None  # partially closed, still open
        vwap = sum((d.lots * (d.price or 0) for d in exits), Decimal(0)) / closed
        open_vwap = sum((d.lots * (d.price or 0) for d in entries), Decimal(0)) / opened
        last = max(exits, key=lambda d: d.time)
        return ClosedTrade(
            position_id=position_id,
            symbol=spec.symbol,
            side=entries[0].side or Side.BUY,
            lots=opened,
            open_price=price_round(open_vwap, spec.tick_size),
            close_price=price_round(vwap, spec.tick_size),
            opened_at=min(d.time for d in entries),
            closed_at=last.time,
            net_profit=sum((d.net for d in deals), Decimal(0)),
            reason=last.reason.value if last.reason else "manual",
        )

    # ------------------------------------------------------------------ trading

    async def _trade_guard(self, coid: str) -> OrderAck | None:
        if self.settings.read_only:
            return _reject(coid, ErrorCode.PERMISSION_DENIED, "Connected in read-only mode.")
        acct = await self._call("account_info")
        if acct is not None:  # the user may have switched accounts inside MT5 since the app connected
            self.is_real = int(acct.trade_mode) == m.ACCOUNT_TRADE_MODE_REAL
            self.is_demo = int(acct.trade_mode) == m.ACCOUNT_TRADE_MODE_DEMO
        if self.is_real and not self.settings.allow_live:
            return _reject(
                coid,
                ErrorCode.PERMISSION_DENIED,
                "This is a REAL-money account. The bot does not trade it until you switch on live trading "
                "in Settings and confirm the risk.",
            )
        term = await self._call("terminal_info")
        if term is None or acct is None:
            raise ConnectionLost(f"lost the connection to {self.product}")
        if not term.trade_allowed or not acct.trade_expert:
            return _reject(coid, ErrorCode.PERMISSION_DENIED, self.trading_off)
        return None

    async def place(self, intent: OrderIntent) -> OrderAck:
        coid = intent.client_order_id
        if coid in self._acks:
            return self._acks[coid].model_copy(update={"duplicate": True})
        ack = await self._place_new(intent)
        self._acks[coid] = ack
        return ack

    def remember(self, client_order_ids: Iterable[str]) -> None:
        """Orders sent before a restart: MetaTrader only gives back our short tag, so learn the tags again."""
        for coid in client_order_ids:
            self._tags[m.order_tag(coid)] = coid

    async def check(self, intent: OrderIntent) -> OrderAck:
        """Would the broker take this order now? Asks MetaTrader's own order check; NOTHING is sent (T26 shadow
        mode), so it also works on a real-money account that the bot may only read."""
        return await self._place_new(intent, dry=True)

    async def _place_new(self, intent: OrderIntent, *, dry: bool = False) -> OrderAck:
        coid = intent.client_order_id
        try:
            spec = await self.spec(intent.symbol)
        except NotFound as e:
            return _reject(coid, ErrorCode.NOT_FOUND, str(e))
        if not lots_valid(spec, intent.lots):
            return _reject(
                coid,
                ErrorCode.INVALID_VOLUME,
                f"{intent.lots} lots is not allowed "
                f"(min {spec.lot_min}, step {spec.lot_step}, max {spec.lot_max})",
            )
        if self.settings.require_stop_loss and intent.stop_loss is None:
            return _reject(coid, ErrorCode.INVALID_STOPS, "Every order needs a stop loss.")
        guard = None if dry else await self._trade_guard(coid)
        if guard is not None:
            return guard
        mode = int(getattr(self._infos[spec.symbol], "trade_mode", 4))
        if mode in (m.SYMBOL_TRADE_MODE_DISABLED, m.SYMBOL_TRADE_MODE_CLOSEONLY) or (
            (mode == m.SYMBOL_TRADE_MODE_LONGONLY and intent.side is Side.SELL)
            or (mode == m.SYMBOL_TRADE_MODE_SHORTONLY and intent.side is Side.BUY)
        ):
            return _reject(
                coid, ErrorCode.PERMISSION_DENIED, f"The broker does not allow this trade on {spec.symbol}."
            )
        try:
            q = await self.quote(spec.symbol)
        except MarketClosed as e:
            return _reject(coid, ErrorCode.MARKET_CLOSED, str(e))

        tick = spec.tick_size
        sl = price_round(intent.stop_loss, tick) if intent.stop_loss is not None else None
        tp = price_round(intent.take_profit, tick) if intent.take_profit is not None else None
        pending = intent.type is not OrderType.MARKET
        if pending:
            assert intent.price is not None
            price = price_round(intent.price, tick)
            err = pending_price_error(intent.side, intent.type, price, q)
            if err:
                return _reject(coid, ErrorCode.INVALID_ORDER, err)
            ref = price
        else:
            price = q.ask if intent.side is Side.BUY else q.bid
            ref = q.bid if intent.side is Side.BUY else q.ask
        err = stops_error(spec, intent.side, ref, sl, tp)
        if err:
            return _reject(coid, ErrorCode.INVALID_STOPS, err)

        tag = m.order_tag(coid)
        if not dry:
            self._tags[tag] = coid
        request: dict[str, Any] = {
            "action": m.TRADE_ACTION_PENDING if pending else m.TRADE_ACTION_DEAL,
            "symbol": spec.symbol,
            "volume": float(intent.lots),
            "type": m.pending_type(intent.side, intent.type)
            if pending
            else (m.ORDER_TYPE_BUY if intent.side is Side.BUY else m.ORDER_TYPE_SELL),
            "price": float(price),
            "sl": float(sl) if sl is not None else 0.0,
            "tp": float(tp) if tp is not None else 0.0,
            "deviation": self._deviation(spec, intent.max_slippage),
            "magic": self.settings.magic,
            "comment": tag,
            "type_time": m.ORDER_TIME_GTC,
            "type_filling": m.filling_mode(
                int(getattr(self._infos[spec.symbol], "filling_mode", 0)), pending=pending
            ),
        }
        if pending and intent.expires_at is not None:
            request["type_time"] = m.ORDER_TIME_SPECIFIED
            request["expiration"] = self.clock.to_server_epoch(intent.expires_at)

        if dry:
            answer = await self._call("order_check", request)
            if answer is None:
                raise ConnectionLost(f"{self.product} did not answer the order check")
            rc = int(answer.retcode)
            if rc not in (0, *m.RETCODES_OK):
                return _reject(coid, *m.retcode_error(rc, str(getattr(answer, "comment", ""))))
            return OrderAck(client_order_id=coid, status=OrderStatus.WORKING, fill_price=price)

        result = await self._call("order_send", request)
        if result is None or int(result.retcode) in (m.RETCODE_TIMEOUT, m.RETCODE_CONNECTION):
            found = await self._find_by_tag(tag, coid, spec.symbol)
            if found is not None:
                return found
            detail = (await self._call("last_error"))[1] if result is None else "timeout"
            raise ConnectionLost(f"order status unknown after {detail}; nothing was found at the broker")
        rc = int(result.retcode)
        if rc not in m.RETCODES_OK:
            code, message = m.retcode_error(rc, str(getattr(result, "comment", "")))
            return _reject(coid, code, message)
        if pending:
            return OrderAck(client_order_id=coid, status=OrderStatus.WORKING, order_id=str(result.order))
        pos_id = await self._position_for_deal(int(result.deal)) or str(result.order)
        fill = m.dec(result.price, spec.digits) if float(result.price or 0) > 0 else None
        return OrderAck(
            client_order_id=coid,
            status=OrderStatus.FILLED,
            order_id=str(result.order),
            position_id=pos_id,
            fill_price=fill,
        )

    def _deviation(self, spec: SymbolSpec, max_slippage: Decimal | None) -> int:
        if max_slippage is None:
            return self.settings.deviation_points
        return int(max_slippage / spec.point)

    async def _position_for_deal(self, deal_ticket: int) -> str | None:
        if not deal_ticket:
            return None
        deals = await self._call("history_deals_get", ticket=deal_ticket)
        return str(deals[0].position_id) if deals else None

    async def _find_by_tag(self, tag: str, coid: str, symbol: str) -> OrderAck | None:
        """After a timeout: did the order reach the broker? Look for our comment tag."""
        for p in await self._rows("positions_get", symbol=symbol):
            if m.tag_matches(str(p.comment), tag):
                return OrderAck(client_order_id=coid, status=OrderStatus.FILLED, position_id=str(p.ticket))
        for o in await self._rows("orders_get", symbol=symbol):
            if m.tag_matches(str(o.comment), tag):
                return OrderAck(client_order_id=coid, status=OrderStatus.WORKING, order_id=str(o.ticket))
        now = self._now()
        deals = await self._rows(
            "history_deals_get",
            self._server_time(now - timedelta(days=1)),
            self._server_time(now + timedelta(days=1)),
        )
        for d in deals:
            if m.tag_matches(str(d.comment), tag) and int(d.entry) == m.DEAL_ENTRY_IN:
                return OrderAck(
                    client_order_id=coid, status=OrderStatus.FILLED, position_id=str(d.position_id)
                )
        return None

    async def modify(
        self, target_id: str, *, stop_loss: Decimal | None = None, take_profit: Decimal | None = None
    ) -> OrderAck:
        ref_id = f"modify-{target_id}"
        guard = await self._trade_guard(ref_id)
        if guard is not None:
            return guard
        ticket = int(target_id) if target_id.isdigit() else -1
        found = await self._call("positions_get", ticket=ticket) if ticket > 0 else None
        if found:
            p = found[0]
            spec = await self.spec(str(p.symbol))
            side = Side.BUY if int(p.type) == m.POSITION_TYPE_BUY else Side.SELL
            q = await self.quote(spec.symbol)
            sl = price_round(stop_loss, spec.tick_size) if stop_loss is not None else None
            tp = price_round(take_profit, spec.tick_size) if take_profit is not None else None
            ref = q.bid if side is Side.BUY else q.ask
            held = [Decimal(repr(float(x))) if x else None for x in (p.sl, p.tp)]
            err = frozen_error(spec, ref, held[0], held[1]) or stops_error(spec, side, ref, sl, tp)
            if err:
                return _reject(ref_id, ErrorCode.INVALID_STOPS, err)
            request = {
                "action": m.TRADE_ACTION_SLTP,
                "symbol": spec.symbol,
                "position": ticket,
                "sl": float(sl)
                if sl is not None
                else float(p.sl),  # MT5 treats 0 as "remove": keep old values
                "tp": float(tp) if tp is not None else float(p.tp),
                "magic": self.settings.magic,
            }
            return await self._send_simple(request, ref_id, OrderStatus.FILLED, position_id=target_id)
        orders = await self._call("orders_get", ticket=ticket) if ticket > 0 else None
        if orders:
            o = orders[0]
            spec = await self.spec(str(o.symbol))
            kind = m.order_from(o, self.clock, spec.digits)
            if kind is None or kind.price is None:
                return _reject(
                    ref_id, ErrorCode.INVALID_ORDER, "This order type cannot be modified by the app."
                )
            sl = price_round(stop_loss, spec.tick_size) if stop_loss is not None else None
            tp = price_round(take_profit, spec.tick_size) if take_profit is not None else None
            err = stops_error(spec, kind.side, kind.price, sl, tp)
            if err:
                return _reject(ref_id, ErrorCode.INVALID_STOPS, err)
            request = {
                "action": m.TRADE_ACTION_MODIFY,
                "order": ticket,
                "symbol": spec.symbol,
                "price": float(o.price_open),
                "sl": float(sl) if sl is not None else float(o.sl),
                "tp": float(tp) if tp is not None else float(o.tp),
                "type_time": int(o.type_time),
                "expiration": int(o.time_expiration),
            }
            return await self._send_simple(request, ref_id, OrderStatus.WORKING, order_id=target_id)
        return _reject(ref_id, ErrorCode.NOT_FOUND, f"No open position or pending order {target_id}.")

    async def cancel(self, order_id: str) -> OrderAck:
        ref_id = f"cancel-{order_id}"
        guard = await self._trade_guard(ref_id)
        if guard is not None:
            return guard
        ticket = int(order_id) if order_id.isdigit() else -1
        if ticket <= 0 or not await self._call("orders_get", ticket=ticket):
            return _reject(ref_id, ErrorCode.NOT_FOUND, f"No pending order {order_id}.")
        request = {"action": m.TRADE_ACTION_REMOVE, "order": ticket}
        return await self._send_simple(request, ref_id, OrderStatus.CANCELLED, order_id=order_id)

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
        ticket = int(position_id) if position_id.isdigit() else -1
        found = await self._call("positions_get", ticket=ticket) if ticket > 0 else None
        if not found:  # already closed (server SL/TP or by hand): never send a close
            return _reject(coid, ErrorCode.NOT_FOUND, f"Position {position_id} is not open.")
        guard = await self._trade_guard(coid)
        if guard is not None:
            return guard
        p = found[0]
        spec = await self.spec(str(p.symbol))
        open_lots = m.lots(p.volume)
        qty = open_lots if lots is None else lots
        remaining = open_lots - qty
        if qty > open_lots or not lots_valid(spec, qty) or (Decimal(0) < remaining < spec.lot_min):
            return _reject(coid, ErrorCode.INVALID_VOLUME, f"Cannot close {qty} of {open_lots} lots.")
        try:
            q = await self.quote(spec.symbol)
        except MarketClosed as e:
            return _reject(coid, ErrorCode.MARKET_CLOSED, str(e))
        is_buy = int(p.type) == m.POSITION_TYPE_BUY
        request = {
            "action": m.TRADE_ACTION_DEAL,
            "symbol": spec.symbol,
            "position": ticket,
            "volume": float(qty),
            "type": m.ORDER_TYPE_SELL if is_buy else m.ORDER_TYPE_BUY,
            "price": float(q.bid if is_buy else q.ask),
            "deviation": self.settings.deviation_points,
            "magic": self.settings.magic,
            "comment": m.order_tag(coid),
            "type_time": m.ORDER_TIME_GTC,
            "type_filling": m.filling_mode(
                int(getattr(self._infos[spec.symbol], "filling_mode", 0)), pending=False
            ),
        }
        result = await self._call("order_send", request)
        if result is None:
            raise ConnectionLost("close status unknown; check positions before retrying")
        rc = int(result.retcode)
        if rc not in m.RETCODES_OK:
            code, message = m.retcode_error(rc, str(getattr(result, "comment", "")))
            return _reject(coid, code, message)
        fill = m.dec(result.price, spec.digits) if float(result.price or 0) > 0 else None
        return OrderAck(
            client_order_id=coid, status=OrderStatus.FILLED, position_id=position_id, fill_price=fill
        )

    async def _send_simple(
        self,
        request: dict[str, Any],
        ref_id: str,
        ok_status: OrderStatus,
        *,
        position_id: str | None = None,
        order_id: str | None = None,
    ) -> OrderAck:
        result = await self._call("order_send", request)
        if result is None:
            raise ConnectionLost(f"request status unknown; {self.product} did not answer")
        rc = int(result.retcode)
        if rc in m.RETCODES_OK or rc == m.RETCODE_NO_CHANGES:
            return OrderAck(
                client_order_id=ref_id, status=ok_status, position_id=position_id, order_id=order_id
            )
        code, message = m.retcode_error(rc, str(getattr(result, "comment", "")))
        return _reject(ref_id, code, message)


def _reject(coid: str, code: ErrorCode, message: str) -> OrderAck:
    return OrderAck(client_order_id=coid, status=OrderStatus.REJECTED, error=code, message=message)
