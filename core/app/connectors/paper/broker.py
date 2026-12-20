"""Paper broker: a realistic simulated account (task T02).

It is driven by bars (``feed_bar``) or by the clock (``advance_to``), and it models:
- bid/ask: bars are BID prices; ask = bid + spread (bar spread, or a default per symbol);
- market fills at ask (buy) / bid (sell) plus adverse slippage;
- limit/stop orders, with gaps filled at the gap price (better for limits, worse for stops);
- stop loss / take profit; when both fall inside one bar the STOP is assumed hit first;
- commission per lot per side; swaps at the 17:00 New York rollover (triple on the set weekday);
- perpetual funding at 00/08/16 UTC; margin and stop-out (closes the worst position first);
- netting or hedging accounts; idempotent ``client_order_id``; optional SQLite persistence.

Known simplifications (documented in docs/connectors/HOWTO.md): positions opened inside a bar are
only checked against their stop for the rest of that bar, and stop-out is evaluated at bar close.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from pydantic import AwareDatetime, Field

from app.connectors.base import Capability, InMemoryBarSource
from app.connectors.errors import MarketClosed, NotFound
from app.domain import (
    AccountState,
    AssetClass,
    Bar,
    CloseReason,
    Deal,
    DealKind,
    ErrorCode,
    FxConverter,
    Order,
    OrderAck,
    OrderIntent,
    OrderStatus,
    OrderType,
    Position,
    PositionMode,
    Quote,
    Side,
    SwapMode,
    SymbolSpec,
    Timeframe,
    lots_valid,
    margin_required,
    price_pnl,
    value_per_price_unit,
)
from app.domain.base import DomainModel, MutableDomainModel
from app.domain.market_hours import funding_times_between, is_market_open, rollovers_between, swap_multiplier
from app.domain.money import ZERO
from app.domain.validation import pending_price_error, stops_error


class PaperConfig(DomainModel):
    account_id: str = "paper-1"
    currency: str = "USD"
    starting_balance: Decimal = Field(default=Decimal(10_000), gt=0)
    position_mode: PositionMode = PositionMode.HEDGING
    commission_per_lot_side: Decimal = Field(default=ZERO, ge=0, description="account currency")
    slippage_points: int = Field(default=0, ge=0)
    default_spread_points: dict[str, int] = Field(default_factory=dict)
    stop_out_level_pct: Decimal = Field(default=Decimal(50), gt=0, lt=100)
    account_leverage: Decimal | None = Field(default=None, gt=0)


class PaperState(MutableDomainModel):
    balance: Decimal
    now: AwareDatetime | None = None
    seq: int = 0
    positions: dict[str, Position] = Field(default_factory=dict)
    orders: dict[str, Order] = Field(default_factory=dict)
    deals: list[Deal] = Field(default_factory=list)
    acks: dict[str, OrderAck] = Field(default_factory=dict)
    prices: dict[str, Quote] = Field(default_factory=dict)
    funding_rates: dict[str, Decimal] = Field(default_factory=dict)


class SqliteStateStore:
    """Keeps the whole paper account as one JSON document in SQLite (survives restarts)."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._path = path
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS paper_state ("
                "id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT NOT NULL, saved_at TEXT NOT NULL)"
            )

    def load(self) -> str | None:
        with closing(sqlite3.connect(self._path)) as conn:
            row = conn.execute("SELECT data FROM paper_state WHERE id = 1").fetchone()
        return None if row is None else str(row[0])

    def save(self, data: str) -> None:
        with closing(sqlite3.connect(self._path)) as conn, conn:
            conn.execute(
                "INSERT INTO paper_state (id, data, saved_at) VALUES (1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET data = excluded.data, saved_at = excluded.saved_at",
                (data, datetime.now(UTC).isoformat()),
            )


class PaperBroker:
    name = "paper"

    def __init__(
        self,
        specs: Iterable[SymbolSpec],
        config: PaperConfig | None = None,
        *,
        fx: FxConverter | None = None,
        bars: InMemoryBarSource | None = None,
        store: SqliteStateStore | None = None,
        slippage: Callable[[SymbolSpec, datetime], Decimal] | None = None,
    ) -> None:
        self.config = config or PaperConfig()
        self._slippage = slippage  # T13: price-unit slippage per fill (e.g. base + k x ATR, x3 near news)
        self._specs = {s.symbol: s for s in specs}
        self._fx = fx
        self._bars = bars or InMemoryBarSource()
        self._store = store
        self._lock = asyncio.Lock()
        self._subscribers: list[asyncio.Queue[Quote]] = []
        self._connected = False
        saved = store.load() if store else None
        self.state = (
            PaperState.model_validate_json(saved)
            if saved
            else PaperState(balance=self.config.starting_balance)
        )

    # ------------------------------------------------------------------ connector API

    @property
    def capabilities(self) -> frozenset[Capability]:
        mode = Capability.HEDGING if self.config.position_mode is PositionMode.HEDGING else Capability.NETTING
        return frozenset(
            {
                Capability.MARKET_DATA,
                Capability.HISTORY,
                Capability.STREAMING,
                Capability.TRADING,
                mode,
                Capability.MODIFY_SLTP,
                Capability.PARTIAL_CLOSE,
                Capability.ACCOUNT_HISTORY,
            }
        )

    @property
    def connected(self) -> bool:
        return self._connected

    async def connect(self) -> None:
        self._connected = True

    async def disconnect(self) -> None:
        self._save()
        self._connected = False

    async def list_symbols(self) -> list[SymbolSpec]:
        return list(self._specs.values())

    async def get_bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        return self._bars.get(symbol, timeframe, start, end)

    async def quote(self, symbol: str) -> Quote:
        q = self.state.prices.get(symbol)
        if q is None:
            raise MarketClosed(f"no price for {symbol} yet")
        return q

    async def stream_quotes(self, symbols: Sequence[str]) -> AsyncIterator[Quote]:
        queue: asyncio.Queue[Quote] = asyncio.Queue()
        self._subscribers.append(queue)
        try:
            while True:
                q = await queue.get()
                if q.symbol in symbols:
                    yield q
        finally:
            self._subscribers.remove(queue)

    async def account(self) -> AccountState:
        return AccountState(
            account_id=self.config.account_id,
            currency=self.config.currency,
            balance=self.state.balance,
            equity=self._equity(),
            margin_used=self._margin_used(),
            leverage=self.config.account_leverage,
            as_of=self._now(),
        )

    async def positions(self) -> list[Position]:
        return [p.model_copy() for p in self.state.positions.values()]

    async def orders(self) -> list[Order]:
        return [o.model_copy() for o in self.state.orders.values()]

    async def place(self, intent: OrderIntent) -> OrderAck:
        async with self._lock:
            ack = self._place(intent)
            self._save()
            return ack

    async def modify(
        self, target_id: str, *, stop_loss: Decimal | None = None, take_profit: Decimal | None = None
    ) -> OrderAck:
        async with self._lock:
            ack = self._modify(target_id, stop_loss, take_profit)
            self._save()
            return ack

    async def cancel(self, order_id: str) -> OrderAck:
        async with self._lock:
            order = self.state.orders.pop(order_id, None)
            if order is None:
                return _reject(f"cancel-{order_id}", ErrorCode.NOT_FOUND, f"no working order {order_id}")
            order.status = OrderStatus.CANCELLED
            self._update_ack(order.client_order_id, status=OrderStatus.CANCELLED)
            self._save()
            return OrderAck(
                client_order_id=order.client_order_id, status=OrderStatus.CANCELLED, order_id=order.id
            )

    async def close(
        self, position_id: str, lots: Decimal | None = None, *, client_order_id: str | None = None
    ) -> OrderAck:
        async with self._lock:
            ack = self._close(position_id, lots, client_order_id)
            self._save()
            return ack

    async def history(self, start: datetime, end: datetime) -> list[Deal]:
        return [d for d in self.state.deals if start <= d.time <= end]

    # ------------------------------------------------------------------ simulation driving

    def set_funding_rate(self, symbol: str, rate: Decimal) -> None:
        """Funding rate per interval (0.0001 = 0.01%). Positive: longs pay shorts."""
        self.state.funding_rates[symbol] = rate

    async def on_bar(self, symbol: str, bar: Bar) -> None:
        async with self._lock:
            self.feed_bar(symbol, bar)

    def feed_bar(self, symbol: str, bar: Bar) -> None:
        """Process one completed BID bar: costs, pending orders, stops/targets, then stop-out."""
        spec = self._spec(symbol)
        prev = self.state.now
        if prev is not None and bar.ts_close < prev:
            raise ValueError(f"bar for {symbol} ends at {bar.ts_close}, before the clock ({prev})")
        spread = (
            bar.spread
            if bar.spread is not None
            else spec.point * self.config.default_spread_points.get(symbol, 0)
        )

        if prev is not None and bar.ts_open > prev:
            self._carry_costs(prev, bar.ts_open)
        self._expire_orders(bar.ts_open)
        self.state.now = bar.ts_open if prev is None else max(prev, bar.ts_open)
        self._set_price(symbol, bar.open, bar.open + spread, bar.ts_open)

        existing = {p.id for p in self.state.positions.values() if p.symbol == symbol}
        self._trigger_orders(spec, bar, spread)
        self._check_exits(spec, bar, spread, existing)

        before_close = self.state.now
        self._set_price(symbol, bar.close, bar.close + spread, bar.ts_close)
        if bar.ts_close > before_close:
            self._carry_costs(before_close, bar.ts_close)
            self.state.now = bar.ts_close
        self._check_stop_out()
        self._save()

    def mark(self, symbol: str, bid: Decimal, ask: Decimal, ts: datetime) -> None:
        """Show one price at ``ts`` without a bar: the backtester's "next bar opens here", so orders decided on
        a closed bar fill at the following open, as they would live."""
        self._spec(symbol)
        if self.state.now is None or ts > self.state.now:
            self.advance_to(ts)
        self._set_price(symbol, bid, ask, ts)

    def advance_to(self, ts: datetime) -> None:
        """Move the clock forward without new prices (charges swaps/funding, expires orders)."""
        now = self.state.now
        if now is not None and ts <= now:
            return
        if now is not None:
            self._carry_costs(now, ts)
        self._expire_orders(ts)
        self.state.now = ts
        self._check_stop_out()
        self._save()

    # ------------------------------------------------------------------ order handling

    def _place(self, intent: OrderIntent) -> OrderAck:
        prior = self.state.acks.get(intent.client_order_id)
        if prior is not None:
            return prior.model_copy(update={"duplicate": True})
        ack = self._place_new(intent)
        self.state.acks[intent.client_order_id] = ack
        return ack

    def _place_new(self, intent: OrderIntent) -> OrderAck:
        coid = intent.client_order_id
        spec = self._specs.get(intent.symbol)
        if spec is None:
            return _reject(coid, ErrorCode.NOT_FOUND, f"unknown symbol {intent.symbol}")
        q = self.state.prices.get(spec.symbol)
        if q is None or not is_market_open(spec, self._now()):
            return _reject(coid, ErrorCode.MARKET_CLOSED, f"{spec.symbol} market is closed")
        if not lots_valid(spec, intent.lots):
            return _reject(
                coid,
                ErrorCode.INVALID_VOLUME,
                f"{intent.lots} lots is not allowed "
                f"(min {spec.lot_min}, step {spec.lot_step}, max {spec.lot_max})",
            )
        if intent.side is Side.SELL and not spec.can_short and not self._reduces_long(spec, intent.lots):
            return _reject(coid, ErrorCode.INVALID_ORDER, "spot crypto cannot be sold short")

        if intent.type is OrderType.MARKET:
            ref = q.bid if intent.side is Side.BUY else q.ask
        else:
            assert intent.price is not None
            ref = intent.price
            err = pending_price_error(intent.side, intent.type, intent.price, q)
            if err:
                return _reject(coid, ErrorCode.INVALID_ORDER, err)
        err = stops_error(spec, intent.side, ref, intent.stop_loss, intent.take_profit)
        if err:
            return _reject(coid, ErrorCode.INVALID_STOPS, err)

        if intent.type is not OrderType.MARKET:
            order = Order(
                id=self._new_id("O"),
                client_order_id=coid,
                symbol=spec.symbol,
                side=intent.side,
                type=intent.type,
                lots=intent.lots,
                price=intent.price,
                stop_loss=intent.stop_loss,
                take_profit=intent.take_profit,
                status=OrderStatus.WORKING,
                created_at=self._now(),
                expires_at=intent.expires_at,
                origin=intent.origin,
            )
            self.state.orders[order.id] = order
            return OrderAck(client_order_id=coid, status=OrderStatus.WORKING, order_id=order.id)

        slip = self._slip(spec)
        fill = q.ask + slip if intent.side is Side.BUY else q.bid - slip
        if not self._margin_ok(spec, intent.side, intent.lots, fill):
            return _reject(coid, ErrorCode.INSUFFICIENT_MARGIN, "not enough free margin for this size")
        pos_id = self._execute(
            spec, intent.side, intent.lots, fill, intent.stop_loss, intent.take_profit, coid, intent.origin
        )
        return OrderAck(client_order_id=coid, status=OrderStatus.FILLED, position_id=pos_id, fill_price=fill)

    def _modify(self, target_id: str, sl: Decimal | None, tp: Decimal | None) -> OrderAck:
        pos = self.state.positions.get(target_id)
        if pos is not None:
            spec = self._spec(pos.symbol)
            err = stops_error(spec, pos.side, self._exit_price(pos), sl, tp)
            if err:
                return _reject(pos.client_order_id, ErrorCode.INVALID_STOPS, err)
            if sl is not None:
                pos.stop_loss = sl
            if tp is not None:
                pos.take_profit = tp
            return OrderAck(
                client_order_id=pos.client_order_id, status=OrderStatus.FILLED, position_id=pos.id
            )
        order = self.state.orders.get(target_id)
        if order is not None:
            assert order.price is not None
            err = stops_error(self._spec(order.symbol), order.side, order.price, sl, tp)
            if err:
                return _reject(order.client_order_id, ErrorCode.INVALID_STOPS, err)
            if sl is not None:
                order.stop_loss = sl
            if tp is not None:
                order.take_profit = tp
            return OrderAck(
                client_order_id=order.client_order_id, status=OrderStatus.WORKING, order_id=order.id
            )
        return _reject(f"modify-{target_id}", ErrorCode.NOT_FOUND, f"nothing with id {target_id}")

    def _close(self, position_id: str, lots: Decimal | None, coid: str | None) -> OrderAck:
        if coid is not None and coid in self.state.acks:
            return self.state.acks[coid].model_copy(update={"duplicate": True})
        coid = coid or f"close-{position_id}-{self.state.seq + 1}"
        ack = self._close_new(position_id, lots, coid)
        self.state.acks[coid] = ack
        return ack

    def _close_new(self, position_id: str, lots: Decimal | None, coid: str) -> OrderAck:
        pos = self.state.positions.get(position_id)
        if pos is None:
            return _reject(coid, ErrorCode.NOT_FOUND, f"no open position {position_id}")
        spec = self._spec(pos.symbol)
        if not is_market_open(spec, self._now()):
            return _reject(coid, ErrorCode.MARKET_CLOSED, f"{spec.symbol} market is closed")
        qty = pos.lots if lots is None else lots
        remaining = pos.lots - qty
        if qty > pos.lots or not lots_valid(spec, qty) or (ZERO < remaining < spec.lot_min):
            return _reject(coid, ErrorCode.INVALID_VOLUME, f"cannot close {qty} of {pos.lots} lots")
        q = self.state.prices[spec.symbol]
        slip = self._slip(spec)
        price = q.bid - slip if pos.side is Side.BUY else q.ask + slip
        self._realize(pos, qty, price, CloseReason.MANUAL)
        return OrderAck(
            client_order_id=coid, status=OrderStatus.FILLED, position_id=position_id, fill_price=price
        )

    def _execute(
        self,
        spec: SymbolSpec,
        side: Side,
        lots: Decimal,
        price: Decimal,
        sl: Decimal | None,
        tp: Decimal | None,
        coid: str,
        origin: str,
    ) -> str:
        """Apply a fill to the book; returns the resulting position id."""
        net = self._net_position(spec.symbol) if self.config.position_mode is PositionMode.NETTING else None
        if net is not None and net.side is not side:
            close_lots = min(lots, net.lots)
            self._realize(net, close_lots, price, CloseReason.REDUCED, charge_commission=False)
            rest = lots - close_lots
            pos_id = (
                self._open_position(spec, side, rest, price, sl, tp, coid, origin) if rest > 0 else net.id
            )
        elif net is not None:
            total = net.lots + lots
            net.open_price = (net.open_price * net.lots + price * lots) / total
            net.lots = total
            if sl is not None:
                net.stop_loss = sl
            if tp is not None:
                net.take_profit = tp
            self._deal(DealKind.ENTRY, spec.symbol, position_id=net.id, side=side, lots=lots, price=price)
            pos_id = net.id
        else:
            pos_id = self._open_position(spec, side, lots, price, sl, tp, coid, origin)
        self._charge_commission(spec.symbol, pos_id, lots, price)
        return pos_id

    def _open_position(
        self,
        spec: SymbolSpec,
        side: Side,
        lots: Decimal,
        price: Decimal,
        sl: Decimal | None,
        tp: Decimal | None,
        coid: str,
        origin: str,
    ) -> str:
        pos = Position(
            id=self._new_id("P"),
            symbol=spec.symbol,
            side=side,
            lots=lots,
            open_price=price,
            open_time=self._now(),
            stop_loss=sl,
            take_profit=tp,
            client_order_id=coid,
            origin=origin,
        )
        self.state.positions[pos.id] = pos
        self._deal(DealKind.ENTRY, spec.symbol, position_id=pos.id, side=side, lots=lots, price=price)
        return pos.id

    def _realize(
        self,
        pos: Position,
        lots: Decimal,
        price: Decimal,
        reason: CloseReason,
        *,
        charge_commission: bool = True,
    ) -> None:
        spec = self._spec(pos.symbol)
        profit = price_pnl(spec, pos.side, lots, pos.open_price, price, self.config.currency, self._fx)
        self.state.balance += profit
        self._deal(
            DealKind.EXIT,
            pos.symbol,
            position_id=pos.id,
            side=pos.side.opposite,
            lots=lots,
            price=price,
            profit=profit,
            reason=reason,
        )
        pos.lots -= lots
        if pos.lots == 0:
            del self.state.positions[pos.id]
        if charge_commission:
            self._charge_commission(pos.symbol, pos.id, lots, price)

    def _charge_commission(self, symbol: str, pos_id: str, lots: Decimal, price: Decimal) -> None:
        """Fixed commission per lot per side, plus the exchange taker fee on the notional when the contract
        has one (crypto)."""
        spec = self._spec(symbol)
        amount = self.config.commission_per_lot_side * lots
        if spec.taker_fee:
            amount += self._to_account(spec.taker_fee * lots * spec.contract_size * price, spec.quote)
        if amount == 0:
            return
        self.state.balance -= amount
        pos = self.state.positions.get(pos_id)
        if pos is not None:
            pos.commission -= amount
        self._deal(DealKind.COMMISSION, symbol, position_id=pos_id, commission=-amount)

    # ------------------------------------------------------------------ bar processing

    def _trigger_orders(self, spec: SymbolSpec, bar: Bar, spread: Decimal) -> None:
        slip = self._slip(spec)
        ask_open, ask_low, ask_high = bar.open + spread, bar.low + spread, bar.high + spread
        for order in [o for o in self.state.orders.values() if o.symbol == spec.symbol]:
            p = order.price
            assert p is not None
            fill: Decimal | None = None
            if order.side is Side.BUY and order.type is OrderType.LIMIT:
                fill = ask_open if ask_open <= p else (p if ask_low <= p else None)
            elif order.side is Side.BUY and order.type is OrderType.STOP:
                fill = ask_open + slip if ask_open >= p else (p + slip if ask_high >= p else None)
            elif order.side is Side.SELL and order.type is OrderType.LIMIT:
                fill = bar.open if bar.open >= p else (p if bar.high >= p else None)
            elif order.side is Side.SELL and order.type is OrderType.STOP:
                fill = bar.open - slip if bar.open <= p else (p - slip if bar.low <= p else None)
            if fill is None:
                continue
            del self.state.orders[order.id]
            if not self._margin_ok(spec, order.side, order.lots, fill):
                order.status = OrderStatus.REJECTED
                self._update_ack(
                    order.client_order_id,
                    status=OrderStatus.REJECTED,
                    error=ErrorCode.INSUFFICIENT_MARGIN,
                    message="not enough free margin when the order triggered",
                )
                continue
            booked = len(self.state.deals)
            pos_id = self._execute(
                spec,
                order.side,
                order.lots,
                fill,
                order.stop_loss,
                order.take_profit,
                order.client_order_id,
                order.origin,
            )
            # the fill names the order it came from, as at a real broker
            self.state.deals[booked:] = [
                d.model_copy(update={"order_id": order.id}) if d.kind is DealKind.ENTRY else d
                for d in self.state.deals[booked:]
            ]
            order.status, order.filled_at, order.fill_price = OrderStatus.FILLED, self._now(), fill
            self._update_ack(
                order.client_order_id, status=OrderStatus.FILLED, position_id=pos_id, fill_price=fill
            )

    def _check_exits(self, spec: SymbolSpec, bar: Bar, spread: Decimal, existing: set[str]) -> None:
        slip = self._slip(spec)
        for pos in [p for p in self.state.positions.values() if p.symbol == spec.symbol]:
            full = pos.id in existing  # opened before this bar: gaps and targets apply
            sl, tp = pos.stop_loss, pos.take_profit
            fill: Decimal | None = None
            reason = CloseReason.STOP_LOSS
            if pos.side is Side.BUY:  # exits at BID
                if sl is not None and full and bar.open <= sl:
                    fill = bar.open - slip
                elif sl is not None and bar.low <= sl:
                    fill = sl - slip
                elif tp is not None and full and bar.open >= tp:
                    fill, reason = bar.open, CloseReason.TAKE_PROFIT
                elif tp is not None and full and bar.high >= tp:
                    fill, reason = tp, CloseReason.TAKE_PROFIT
            else:  # exits at ASK
                ao, al, ah = bar.open + spread, bar.low + spread, bar.high + spread
                if sl is not None and full and ao >= sl:
                    fill = ao + slip
                elif sl is not None and ah >= sl:
                    fill = sl + slip
                elif tp is not None and full and ao <= tp:
                    fill, reason = ao, CloseReason.TAKE_PROFIT
                elif tp is not None and full and al <= tp:
                    fill, reason = tp, CloseReason.TAKE_PROFIT
            if fill is not None:
                self._realize(pos, pos.lots, fill, reason)

    def _carry_costs(self, start: datetime, end: datetime) -> None:
        ccy = self.config.currency
        for r in rollovers_between(start, end):
            for pos in list(self.state.positions.values()):
                spec = self._spec(pos.symbol)
                if spec.swap_mode is SwapMode.NONE or spec.is_24_7:
                    continue
                nights = swap_multiplier(r, spec.swap_triple_weekday)
                if nights == 0:
                    continue
                rate = spec.swap_long if pos.side is Side.BUY else spec.swap_short
                if spec.swap_mode is SwapMode.MONEY:
                    amount = self._to_account(rate * pos.lots * nights, spec.swap_ccy or spec.tick_value_ccy)
                else:
                    amount = rate * spec.point * value_per_price_unit(spec, pos.lots, ccy, self._fx) * nights
                self._book_cost(pos, DealKind.SWAP, amount, r)
        for pos in list(self.state.positions.values()):
            spec = self._spec(pos.symbol)
            if spec.asset_class is not AssetClass.CRYPTO_PERP or spec.funding_interval_hours is None:
                continue
            rate = self.state.funding_rates.get(spec.symbol, ZERO)
            for t in funding_times_between(start, end, spec.funding_interval_hours):
                mark = self.state.prices[spec.symbol].bid
                notional = pos.lots * spec.contract_size * mark
                amount = self._to_account(-pos.side.sign * notional * rate, spec.quote)
                self._book_cost(pos, DealKind.FUNDING, amount, t)

    def _book_cost(self, pos: Position, kind: DealKind, amount: Decimal, at: datetime) -> None:
        if amount == 0:
            return
        self.state.balance += amount
        pos.swap += amount
        self.state.deals.append(
            Deal(id=self._new_id("D"), symbol=pos.symbol, kind=kind, time=at, position_id=pos.id, swap=amount)
        )

    def _check_stop_out(self) -> None:
        while self.state.positions:
            used = self._margin_used()
            if used == 0 or self._equity() / used * 100 >= self.config.stop_out_level_pct:
                return
            worst = min(self.state.positions.values(), key=self._unrealized)
            self._realize(worst, worst.lots, self._exit_price(worst), CloseReason.STOP_OUT)

    def _expire_orders(self, ts: datetime) -> None:
        for order in list(self.state.orders.values()):
            if order.expires_at is not None and order.expires_at <= ts:
                del self.state.orders[order.id]
                order.status = OrderStatus.EXPIRED
                self._update_ack(order.client_order_id, status=OrderStatus.EXPIRED)

    # ------------------------------------------------------------------ helpers

    def _spec(self, symbol: str) -> SymbolSpec:
        try:
            return self._specs[symbol]
        except KeyError:
            raise NotFound(f"unknown symbol {symbol}") from None

    def _now(self) -> datetime:
        return self.state.now or datetime.now(UTC)

    def _new_id(self, prefix: str) -> str:
        self.state.seq += 1
        return f"{prefix}{self.state.seq}"

    def _slip(self, spec: SymbolSpec) -> Decimal:
        if self._slippage is not None:
            return self._slippage(spec, self._now())
        return spec.point * self.config.slippage_points

    def _to_account(self, amount: Decimal, ccy: str) -> Decimal:
        if ccy == self.config.currency:
            return amount
        if self._fx is None:
            raise ValueError(f"need an FX converter for {ccy}->{self.config.currency}")
        return self._fx.convert(amount, ccy, self.config.currency)

    def _set_price(self, symbol: str, bid: Decimal, ask: Decimal, ts: datetime) -> None:
        q = Quote(symbol=symbol, ts=ts, bid=bid, ask=ask)
        self.state.prices[symbol] = q
        for sub in self._subscribers:
            sub.put_nowait(q)

    def _exit_price(self, pos: Position) -> Decimal:
        q = self.state.prices[pos.symbol]
        return q.bid if pos.side is Side.BUY else q.ask

    def _unrealized(self, pos: Position) -> Decimal:
        spec = self._spec(pos.symbol)
        return price_pnl(
            spec, pos.side, pos.lots, pos.open_price, self._exit_price(pos), self.config.currency, self._fx
        )

    def _equity(self) -> Decimal:
        return self.state.balance + sum((self._unrealized(p) for p in self.state.positions.values()), ZERO)

    def _margin_for(self, spec: SymbolSpec, lots: Decimal, price: Decimal) -> Decimal:
        rate = spec.margin_rate
        if self.config.account_leverage is not None:
            rate = max(rate, 1 / self.config.account_leverage)
        return margin_required(spec, lots, price, self.config.currency, self._fx) * rate / spec.margin_rate

    def _margin_used(self) -> Decimal:
        return sum(
            (
                self._margin_for(self._spec(p.symbol), p.lots, self.state.prices[p.symbol].bid)
                for p in self.state.positions.values()
            ),
            ZERO,
        )

    def _net_position(self, symbol: str) -> Position | None:
        return next((p for p in self.state.positions.values() if p.symbol == symbol), None)

    def _reduces_long(self, spec: SymbolSpec, lots: Decimal) -> bool:
        if self.config.position_mode is not PositionMode.NETTING:
            return False
        pos = self._net_position(spec.symbol)
        return pos is not None and pos.side is Side.BUY and pos.lots >= lots

    def _margin_ok(self, spec: SymbolSpec, side: Side, lots: Decimal, price: Decimal) -> bool:
        added = lots
        if self.config.position_mode is PositionMode.NETTING:
            pos = self._net_position(spec.symbol)
            if pos is not None and pos.side is not side:
                added = max(ZERO, lots - pos.lots)
        if added == 0:
            return True
        commission = self.config.commission_per_lot_side * lots
        return self._equity() - commission - self._margin_used() >= self._margin_for(spec, added, price)

    def _deal(
        self,
        kind: DealKind,
        symbol: str,
        *,
        position_id: str | None = None,
        side: Side | None = None,
        lots: Decimal = ZERO,
        price: Decimal | None = None,
        profit: Decimal = ZERO,
        commission: Decimal = ZERO,
        reason: CloseReason | None = None,
    ) -> None:
        self.state.deals.append(
            Deal(
                id=self._new_id("D"),
                symbol=symbol,
                kind=kind,
                time=self._now(),
                position_id=position_id,
                side=side,
                lots=lots,
                price=price,
                profit=profit,
                commission=commission,
                reason=reason,
            )
        )

    def _update_ack(
        self,
        coid: str,
        *,
        status: OrderStatus,
        position_id: str | None = None,
        fill_price: Decimal | None = None,
        error: ErrorCode | None = None,
        message: str = "",
    ) -> None:
        old = self.state.acks.get(coid)
        if old is None:
            return
        self.state.acks[coid] = old.model_copy(
            update={
                "status": status,
                "position_id": position_id or old.position_id,
                "fill_price": fill_price or old.fill_price,
                "error": error,
                "message": message or old.message,
            }
        )

    def _save(self) -> None:
        if self._store is not None:
            self._store.save(self.state.model_dump_json())


def _reject(coid: str, code: ErrorCode, message: str) -> OrderAck:
    return OrderAck(client_order_id=coid, status=OrderStatus.REJECTED, error=code, message=message)
