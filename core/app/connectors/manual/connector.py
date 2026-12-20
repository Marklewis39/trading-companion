"""Manual mode (T06): for any platform the bot cannot connect to. The bot makes a trade ticket, the user places the
trade in their own platform and says so here with the price they got.

Nothing is ever sent anywhere. Every "order" becomes a ticket for the user:

- ``open``: place this trade. "I placed it" turns it into a position; "I skipped it" or the expiry takes it away.
- ``change``: move the stop or target of a trade to these prices.
- ``close``: close this trade, or part of it, now.

The book only changes when the user confirms, so it shows what is really true at their platform, and the journal,
the risk limits and the statistics work the same as with a connected account. Prices come from another connector.
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, Field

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
    StaticFxConverter,
    SymbolSpec,
    Timeframe,
    floor_to_step,
    lots_valid,
)
from app.domain.base import MutableDomainModel
from app.domain.money import FxConverter, uuid7
from app.domain.sizing import margin_required, money_at_risk, price_pnl
from app.domain.validation import pending_price_error, stops_error

from ..base import Capability, Connector
from ..errors import NotFound
from ..registry import register

MARKET_TICKET_LIFE = timedelta(minutes=15)  # a "buy now" ticket is stale after this


class ManualError(ValueError):
    """With a plain-language message for the user."""


class Ticket(MutableDomainModel):
    id: str = Field(default_factory=lambda: str(uuid7()))
    kind: Literal["open", "change", "close"]
    symbol: str
    side: Side  # of the trade (for "close": the side of the trade being closed)
    lots: Decimal
    type: OrderType = OrderType.MARKET
    price: Decimal | None = (
        None  # pending orders: the order price; otherwise the price when the ticket was made
    )
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    position_id: str | None = None
    client_order_id: str = ""
    origin: str = "manual"
    created_at: AwareDatetime
    expires_at: AwareDatetime | None = None


class Contract(MutableDomainModel):
    """The user's own broker's contract, entered once per market."""

    contract_size: Decimal = Field(gt=0)
    lot_min: Decimal = Field(gt=0)
    lot_step: Decimal = Field(gt=0)


class Book(MutableDomainModel):
    currency: str = "USD"
    balance: Decimal = Decimal(1000)
    leverage: Decimal = Decimal(100)
    tickets: dict[str, Ticket] = Field(default_factory=dict)
    positions: dict[str, Position] = Field(default_factory=dict)
    deals: list[Deal] = Field(default_factory=list)
    contracts: dict[str, Contract] = Field(default_factory=dict)
    touched: dict[str, Literal["stop", "target"]] = Field(
        default_factory=dict
    )  # price reached it: did it close?


def _reject(coid: str, code: ErrorCode, message: str) -> OrderAck:
    return OrderAck(client_order_id=coid, status=OrderStatus.REJECTED, error=code, message=message)


@register("manual")
class ManualConnector:
    name = "manual"
    is_demo = False
    is_real = False  # the app sends nothing, so it never loses real money by itself

    def __init__(
        self,
        prices: Connector,
        path: Path | str = ":memory:",
        *,
        fx: FxConverter | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.prices, self._now = prices, now
        self.fx: FxConverter = fx or StaticFxConverter()
        self._last: dict[str, Quote] = {}
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute(
            "create table if not exists manual (id integer primary key check (id = 1), body text)"
        )
        row = self.db.execute("select body from manual").fetchone()
        self.book = Book.model_validate_json(row[0]) if row else Book()

    def save(self) -> None:
        with self.db:
            self.db.execute(
                "insert into manual values (1, ?) on conflict(id) do update set body = excluded.body",
                (self.book.model_dump_json(),),
            )

    # ---------------------------------------------------------------- prices: passed through

    @property
    def capabilities(self) -> frozenset[Capability]:
        mine = {Capability.TRADING, Capability.HEDGING, Capability.MODIFY_SLTP, Capability.PARTIAL_CLOSE,
                Capability.ACCOUNT_HISTORY}  # fmt: skip
        market = {Capability.MARKET_DATA, Capability.HISTORY, Capability.STREAMING}
        return frozenset(mine | (self.prices.capabilities & market))

    @property
    def connected(self) -> bool:
        return self.prices.connected

    async def connect(self) -> None:
        await self.prices.connect()

    async def disconnect(self) -> None:
        await self.prices.disconnect()

    async def list_symbols(self) -> list[SymbolSpec]:
        return [self._mine(s) for s in await self.prices.list_symbols()]

    def _mine(self, spec: SymbolSpec) -> SymbolSpec:
        c = self.book.contracts.get(spec.symbol)
        if c is None:
            return spec
        return spec.model_copy(update={
            "contract_size": c.contract_size, "lot_min": c.lot_min, "lot_step": c.lot_step,
            "tick_value": spec.tick_value * c.contract_size / spec.contract_size,
        })  # fmt: skip

    async def spec(self, symbol: str) -> SymbolSpec:
        for s in await self.list_symbols():
            if s.symbol == symbol:
                return s
        raise NotFound(f"unknown market {symbol}")

    async def get_bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        return await self.prices.get_bars(symbol, timeframe, start, end)

    async def quote(self, symbol: str) -> Quote:
        q = await self.prices.quote(symbol)
        self.seen(q)
        return q

    def stream_quotes(self, symbols: Sequence[str]) -> AsyncIterator[Quote]:
        return self.prices.stream_quotes(symbols)

    def seen(self, q: Quote) -> None:
        """Every price passes here: notes when one reaches the stop or target of a trade the user holds."""
        self._last[q.symbol] = q
        for p in self.book.positions.values():
            if p.symbol != q.symbol or p.id in self.book.touched or q.ts < p.open_time:
                continue
            s, out = p.side.sign, q.bid if p.side is Side.BUY else q.ask
            hit: Literal["stop", "target"] | None = None
            if p.stop_loss is not None and (out - p.stop_loss) * s <= 0:
                hit = "stop"
            elif p.take_profit is not None and (out - p.take_profit) * s >= 0:
                hit = "target"
            if hit is not None:
                self.book.touched[p.id] = hit
                self.save()

    # ---------------------------------------------------------------- the user's account

    async def account(self) -> AccountState:
        b = self.book
        specs = {s.symbol: s for s in await self.list_symbols()}
        open_pnl = used = Decimal(0)
        for p in b.positions.values():
            q = self._last.get(p.symbol) or await self.quote(p.symbol)
            out = q.bid if p.side is Side.BUY else q.ask
            spec = specs[p.symbol]
            open_pnl += price_pnl(spec, p.side, p.lots, p.open_price, out, b.currency, self.fx)
            used += (
                margin_required(spec, p.lots, p.open_price, b.currency, self.fx)
                / spec.margin_rate
                / b.leverage
            )
        return AccountState(account_id="manual", currency=b.currency, balance=b.balance, equity=b.balance + open_pnl,
                            margin_used=used, leverage=b.leverage, as_of=self._now())  # fmt: skip

    async def positions(self) -> list[Position]:
        return [p.model_copy() for p in self.book.positions.values()]

    async def orders(self) -> list[Order]:
        self.expire()
        return [
            Order(id=t.id, client_order_id=t.client_order_id, symbol=t.symbol, side=t.side, type=t.type, lots=t.lots,
                  price=t.price, stop_loss=t.stop_loss, take_profit=t.take_profit, status=OrderStatus.WORKING,
                  created_at=t.created_at, expires_at=t.expires_at, origin=t.origin)
            for t in self.book.tickets.values() if t.kind == "open"
        ]  # fmt: skip

    def expire(self) -> None:
        now = self._now()
        old = [i for i, t in self.book.tickets.items() if t.expires_at is not None and t.expires_at <= now]
        for i in old:
            del self.book.tickets[i]
        if old:
            self.save()

    async def history(self, start: datetime, end: datetime) -> list[Deal]:
        return [d for d in self.book.deals if start <= d.time <= end]

    # ---------------------------------------------------------------- "orders" become tickets

    async def place(self, intent: OrderIntent) -> OrderAck:
        coid = intent.client_order_id
        for t in self.book.tickets.values():
            if t.client_order_id == coid:
                return OrderAck(
                    client_order_id=coid, status=OrderStatus.WORKING, order_id=t.id, duplicate=True
                )
        for p in self.book.positions.values():
            if p.client_order_id == coid:
                return OrderAck(client_order_id=coid, status=OrderStatus.FILLED, order_id=p.id, position_id=p.id,
                                fill_price=p.open_price, duplicate=True)  # fmt: skip
        try:
            spec = await self.spec(intent.symbol)
        except NotFound as e:
            return _reject(coid, ErrorCode.NOT_FOUND, str(e))
        if not lots_valid(spec, intent.lots):
            return _reject(coid, ErrorCode.INVALID_VOLUME,
                           f"{intent.lots} is not an allowed size (min {spec.lot_min}, step {spec.lot_step})")  # fmt: skip
        q = await self.quote(intent.symbol)
        ref = q.bid if intent.side is Side.BUY else q.ask
        price = q.ask if intent.side is Side.BUY else q.bid
        if intent.price is not None:
            ref = price = intent.price
            err = pending_price_error(intent.side, intent.type, price, q)
            if err:
                return _reject(coid, ErrorCode.INVALID_ORDER, err)
        err = stops_error(spec, intent.side, ref, intent.stop_loss, intent.take_profit)
        if err:
            return _reject(coid, ErrorCode.INVALID_STOPS, err)
        now = self._now()
        expires = intent.expires_at or (now + MARKET_TICKET_LIFE if intent.type is OrderType.MARKET else None)
        t = Ticket(kind="open", symbol=intent.symbol, side=intent.side, lots=intent.lots, type=intent.type,
                   price=price, stop_loss=intent.stop_loss, take_profit=intent.take_profit, client_order_id=coid,
                   origin=intent.origin, created_at=now, expires_at=expires)  # fmt: skip
        self.book.tickets[t.id] = t
        self.save()
        return OrderAck(client_order_id=coid, status=OrderStatus.WORKING, order_id=t.id,
                        message="Ticket ready: place it in your own platform, then say so here.")  # fmt: skip

    async def modify(
        self, target_id: str, *, stop_loss: Decimal | None = None, take_profit: Decimal | None = None
    ) -> OrderAck:
        waiting = self.book.tickets.get(target_id)
        if waiting is not None and waiting.kind == "open":  # not placed yet: simply change the ticket
            waiting.stop_loss = stop_loss if stop_loss is not None else waiting.stop_loss
            waiting.take_profit = take_profit if take_profit is not None else waiting.take_profit
            self.save()
            return OrderAck(
                client_order_id=waiting.client_order_id, status=OrderStatus.WORKING, order_id=target_id
            )
        p = self.book.positions.get(target_id)
        if p is None:
            return _reject("", ErrorCode.NOT_FOUND, "That trade is not in your list.")
        sl = stop_loss if stop_loss is not None else p.stop_loss
        tp = take_profit if take_profit is not None else p.take_profit
        q = await self.quote(p.symbol)
        err = stops_error(await self.spec(p.symbol), p.side, q.bid if p.side is Side.BUY else q.ask, sl, tp)
        if err:
            return _reject(p.client_order_id, ErrorCode.INVALID_STOPS, err)
        return self._ask(p, "change", p.lots, sl, tp)

    async def close(
        self, position_id: str, lots: Decimal | None = None, *, client_order_id: str | None = None
    ) -> OrderAck:
        p = self.book.positions.get(position_id)
        if p is None:
            return _reject(client_order_id or "", ErrorCode.NOT_FOUND, "That trade is not in your list.")
        size = min(lots, p.lots) if lots is not None else p.lots
        if size <= 0 or (size != p.lots and not lots_valid(await self.spec(p.symbol), size)):
            return _reject(p.client_order_id, ErrorCode.INVALID_VOLUME, f"{lots} is not an allowed size")
        return self._ask(p, "close", size, p.stop_loss, p.take_profit)

    def _ask(self, p: Position, kind: Literal["change", "close"], lots: Decimal, sl: Decimal | None,
             tp: Decimal | None) -> OrderAck:  # fmt: skip
        """One waiting request of each kind per trade: a newer one replaces it, so the user never sees two."""
        for i, t in list(self.book.tickets.items()):
            if t.position_id == p.id and t.kind == kind:
                if (t.lots, t.stop_loss, t.take_profit) == (lots, sl, tp):
                    return self._to_do(t, p)  # already asked
                del self.book.tickets[i]
        q = self._last.get(p.symbol)
        t = Ticket(kind=kind, symbol=p.symbol, side=p.side, lots=lots, stop_loss=sl, take_profit=tp,
                   price=(q.bid if p.side is Side.BUY else q.ask) if q else None, position_id=p.id,
                   client_order_id=p.client_order_id, created_at=self._now())  # fmt: skip
        self.book.tickets[t.id] = t
        self.save()
        return self._to_do(t, p)

    def _to_do(self, t: Ticket, p: Position) -> OrderAck:
        return OrderAck(client_order_id=p.client_order_id, status=OrderStatus.WORKING, order_id=t.id, position_id=p.id,
                        message="Do this in your own platform, then say so here.")  # fmt: skip

    async def cancel(self, order_id: str) -> OrderAck:
        t = self.book.tickets.get(order_id)
        if t is None:
            return _reject("", ErrorCode.NOT_FOUND, "That ticket is gone.")
        self.skipped(order_id)
        return OrderAck(client_order_id=t.client_order_id, status=OrderStatus.CANCELLED, order_id=order_id)

    # ---------------------------------------------------------------- what the user says

    def skipped(self, ticket_id: str) -> Ticket:
        t = self.book.tickets.pop(ticket_id, None)
        if t is None:
            raise ManualError("That ticket is gone: it expired or was already answered.")
        self.save()
        return t

    async def done(
        self,
        ticket_id: str,
        *,
        price: Decimal | None = None,
        lots: Decimal | None = None,
        profit: Decimal | None = None,
    ) -> Ticket:
        """The user did what the ticket asked. ``price``: what they got; ``profit``: what their platform shows."""
        t = self.book.tickets.get(ticket_id)
        if t is None:
            raise ManualError("That ticket is gone: it expired or was already answered.")
        if t.kind == "open":
            await self._opened(t, price, lots)
        elif t.position_id not in self.book.positions:
            pass  # the trade is already closed: nothing left to change
        elif t.kind == "change":
            p = self.book.positions[t.position_id]
            p.stop_loss, p.take_profit = t.stop_loss, t.take_profit
            self.book.touched.pop(p.id, None)
        else:
            if price is None:
                raise ManualError("Enter the price the trade closed at.")
            await self.closed(t.position_id, price, lots=t.lots, profit=profit)
        self.book.tickets.pop(ticket_id, None)
        self.save()
        return t

    async def _opened(self, t: Ticket, price: Decimal | None, lots: Decimal | None) -> None:
        if price is None or price <= 0:
            raise ManualError("Enter the price you got.")
        if t.price is not None and not (Decimal("0.8") < price / t.price < Decimal("1.25")):
            raise ManualError(
                f"{price} is far from the ticket's price {t.price}. Check for a typing mistake."
            )
        if t.stop_loss is not None and (price - t.stop_loss) * t.side.sign <= 0:
            raise ManualError(
                f"{price} is already past your stop {t.stop_loss}. Check the price you entered."
            )
        size = lots if lots is not None else t.lots
        if not lots_valid(await self.spec(t.symbol), size):
            raise ManualError(f"{size} is not a size your broker allows for {t.symbol}.")
        now = self._now()
        # the trade keeps the ticket's id, so the app knows which order became which trade
        self.book.positions[t.id] = Position(
            id=t.id, symbol=t.symbol, side=t.side, lots=size, open_price=price, open_time=now, stop_loss=t.stop_loss,
            take_profit=t.take_profit, client_order_id=t.client_order_id, origin="app",
        )  # fmt: skip
        self._deal(t.id, DealKind.ENTRY, t.side, size, price, t.symbol)

    async def closed(
        self,
        position_id: str,
        price: Decimal,
        *,
        lots: Decimal | None = None,
        profit: Decimal | None = None,
        reason: CloseReason | None = None,
    ) -> None:
        p = self.book.positions.get(position_id)
        if p is None:
            raise ManualError("That trade is not in your list any more.")
        if price <= 0 or not (Decimal("0.5") < price / p.open_price < Decimal(2)):
            raise ManualError(f"{price} is far from your entry {p.open_price}. Check for a typing mistake.")
        size = min(lots, p.lots) if lots is not None else p.lots
        spec = await self.spec(p.symbol)
        own = price_pnl(spec, p.side, size, p.open_price, price, self.book.currency, self.fx)
        got = profit if profit is not None else own.quantize(Decimal("0.01"))
        hit = self.book.touched.get(position_id)
        why = reason or {"stop": CloseReason.STOP_LOSS, "target": CloseReason.TAKE_PROFIT}.get(hit or "", CloseReason.MANUAL)  # fmt: skip
        self._deal(p.id, DealKind.EXIT, p.side.opposite, size, price, p.symbol, got, why)
        self.book.balance += got
        left = floor_to_step(p.lots - size, spec.lot_step)
        if left > 0:
            p.lots = left
        else:
            del self.book.positions[position_id]
            self.book.touched.pop(position_id, None)
            for i, t in list(self.book.tickets.items()):
                if t.position_id == position_id:
                    del self.book.tickets[i]
        self.save()

    def _deal(self, pid: str, kind: DealKind, side: Side, lots: Decimal, price: Decimal, symbol: str,
              profit: Decimal = Decimal(0), reason: CloseReason | None = None) -> None:  # fmt: skip
        self.book.deals.append(Deal(id=str(uuid7()), symbol=symbol, kind=kind, time=self._now(), position_id=pid,
                                    order_id=pid, side=side, lots=lots, price=price, profit=profit, reason=reason))  # fmt: skip

    async def set_account(self, *, balance: Decimal | None = None, currency: str | None = None,
                          leverage: Decimal | None = None) -> None:  # fmt: skip
        if currency and currency != self.book.currency:
            if self.book.positions or self.book.deals:
                raise ManualError("The currency cannot change once there are trades in the book.")
            self.book.currency = currency
        if balance is not None:
            if balance <= 0:
                raise ManualError("Enter a balance above zero.")
            self.book.balance = balance
        if leverage is not None:
            if leverage < 1:
                raise ManualError("Leverage starts at 1.")
            self.book.leverage = leverage
        self.save()

    async def set_contract(self, symbol: str, contract: Contract) -> None:
        await self.spec(symbol)  # must exist
        if any(p.symbol == symbol for p in self.book.positions.values()):
            raise ManualError(f"Close your {symbol} trade first: its size is counted with the old contract.")
        self.book.contracts[symbol] = contract
        self.save()

    async def risk_of(self, t: Ticket) -> tuple[Decimal, Decimal] | None:
        """(money at risk in the account currency, share of equity) of an ``open`` ticket."""
        if t.price is None or t.stop_loss is None:
            return None
        money = money_at_risk(
            await self.spec(t.symbol), t.lots, t.price, t.stop_loss, self.book.currency, self.fx
        )
        equity = (await self.account()).equity
        return money, (money / equity if equity > 0 else Decimal(0))
