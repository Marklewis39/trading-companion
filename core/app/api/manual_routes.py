"""Endpoints of manual mode (T06): the tickets waiting for the user, and what the user says about them."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.connectors.errors import ConnectorError
from app.connectors.manual import Contract, ManualConnector, ManualError, Ticket
from app.domain import Side, canonical_symbol
from app.domain.sizing import price_pnl
from app.journal import AuditType

from .auth import Scope as S

if TYPE_CHECKING:
    from .server import CoreServices


class DoneBody(BaseModel):
    price: Decimal | None = Field(default=None, gt=0)
    lots: Decimal | None = Field(default=None, gt=0)
    profit: Decimal | None = None


class ClosedBody(BaseModel):
    price: Decimal = Field(gt=0)
    lots: Decimal | None = Field(default=None, gt=0)
    profit: Decimal | None = None


class AccountBody(BaseModel):
    balance: Decimal | None = Field(default=None, gt=0)
    currency: str | None = Field(default=None, pattern="^[A-Z]{3,5}$")
    leverage: Decimal | None = Field(default=None, ge=1, le=3000)


class ContractBody(BaseModel):
    contract_size: Decimal = Field(gt=0)
    lot_min: Decimal = Field(gt=0)
    lot_step: Decimal = Field(gt=0)


def plain(v: Decimal) -> str:
    """2400.50 -> "2400.5", 100000 -> "100000" (never 1E+5)."""
    text = f"{v:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def ticket_text(t: Ticket, risk: tuple[Decimal, Decimal] | None, currency: str) -> str:
    """What gets copied, or scanned with a phone: short lines in the order trading apps ask for them."""
    name = canonical_symbol(t.symbol)
    if t.kind == "close":
        return f"CLOSE {name}\nSize: {plain(t.lots)} lots"
    if t.kind == "change":
        lines = [f"CHANGE {name}"]
    else:
        how = (
            "now at market"
            if t.type.value == "market"
            else f"{t.type.value} at {plain(t.price or Decimal(0))}"
        )
        lines = [f"{t.side.value.upper()} {name} {how}", f"Size: {plain(t.lots)} lots"]
    if t.stop_loss is not None:
        lines.append(f"Stop loss: {plain(t.stop_loss)}")
    if t.take_profit is not None:
        lines.append(f"Take profit: {plain(t.take_profit)}")
    if risk is not None:
        lines.append(f"Risk: {risk[0]:.2f} {currency} ({risk[1] * 100:.2f}%)")
    if t.expires_at is not None:
        lines.append(f"Valid until {t.expires_at:%d %b %H:%M} UTC")
    return "\n".join(lines)


async def view(m: ManualConnector) -> dict[str, Any]:
    m.expire()
    b = m.book
    acct = await m.account()
    specs = {s.symbol: s for s in await m.list_symbols()}
    tickets = []
    for t in b.tickets.values():
        risk = None
        if t.kind == "open":
            try:
                risk = await m.risk_of(t)
            except ValueError:  # the exchange rate is not known yet
                risk = None
        tickets.append(t.model_dump(mode="json") | {
            "risk": f"{risk[0]:.2f}" if risk else None, "risk_pct": float(risk[1]) if risk else None,
            "text": ticket_text(t, risk, b.currency),
        })  # fmt: skip
    positions = []
    for p in b.positions.values():
        q = m._last.get(p.symbol)
        out = None if q is None else q.bid if p.side is Side.BUY else q.ask
        pnl = (
            None
            if out is None
            else price_pnl(specs[p.symbol], p.side, p.lots, p.open_price, out, b.currency, m.fx)
        )
        positions.append(p.model_dump(mode="json") | {
            "price": str(out) if out is not None else None, "pnl": f"{pnl:.2f}" if pnl is not None else None,
            "touched": b.touched.get(p.id),
        })  # fmt: skip
    return {
        "account": {"balance": f"{b.balance:.2f}", "equity": f"{acct.equity:.2f}", "currency": b.currency,
                    "leverage": str(b.leverage), "can_change_currency": not (b.positions or b.deals)},
        "tickets": tickets,
        "positions": positions,
        "contracts": {k: c.model_dump(mode="json") for k, c in b.contracts.items()},
    }  # fmt: skip


def add_routes(api: FastAPI, core: CoreServices, need: Callable[[S], Any]) -> None:
    read, settings, trade = Depends(need(S.READ)), Depends(need(S.SETTINGS)), Depends(need(S.TRADE))

    def book() -> ManualConnector:
        m = core.engine.live
        if not isinstance(m, ManualConnector):
            raise HTTPException(409, "Manual mode is not switched on")
        return m

    async def after(m: ManualConnector) -> dict[str, Any]:
        await core.engine.reconcile()  # the journal and the risk counters learn it at once
        return await view(m)

    def note(by: str, what: str, **data: Any) -> None:
        core.audit.append(AuditType.ORDER_EVENT, what, {"by": by, "manual": True} | data)

    @api.get("/v1/manual")
    async def get_manual(_: Any = read) -> dict[str, Any]:
        m = core.engine.live
        if not isinstance(m, ManualConnector):
            return {"on": False}
        return {"on": True} | await view(m)

    @api.post("/v1/manual/tickets/{ticket_id}:done")
    async def done(ticket_id: str, body: DoneBody, p: Any = trade) -> dict[str, Any]:
        m = book()
        try:
            t = await m.done(ticket_id, price=body.price, lots=body.lots, profit=body.profit)
        except (ManualError, ConnectorError) as e:
            raise HTTPException(409, str(e)) from None
        note(p.name, f"manual_{t.kind}", symbol=t.symbol, price=str(body.price))
        return await after(m)

    @api.post("/v1/manual/tickets/{ticket_id}:skip")
    async def skip(ticket_id: str, p: Any = trade) -> dict[str, Any]:
        m = book()
        try:
            t = m.skipped(ticket_id)
        except ManualError as e:
            raise HTTPException(409, str(e)) from None
        note(p.name, "manual_skipped", symbol=t.symbol, kind=t.kind)
        return await after(m)

    @api.post("/v1/manual/positions/{position_id}:closed")
    async def closed(position_id: str, body: ClosedBody, p: Any = trade) -> dict[str, Any]:
        m = book()
        try:
            await m.closed(position_id, body.price, lots=body.lots, profit=body.profit)
        except (ManualError, ConnectorError) as e:
            raise HTTPException(409, str(e)) from None
        note(p.name, "manual_closed", position_id=position_id, price=str(body.price))
        return await after(m)

    @api.post("/v1/manual/positions/{position_id}:still_open")
    async def still_open(position_id: str, _: Any = trade) -> dict[str, Any]:
        """The price touched the stop or target here, but the user's platform did not close the trade."""
        m = book()
        m.book.touched.pop(position_id, None)
        m.save()
        return await view(m)

    @api.put("/v1/manual/account")
    async def account(body: AccountBody, p: Any = settings) -> dict[str, Any]:
        m = book()
        try:
            await m.set_account(balance=body.balance, currency=body.currency, leverage=body.leverage)
        except ManualError as e:
            raise HTTPException(409, str(e)) from None
        core.audit.append(AuditType.SETTING_CHANGED, "manual_account", {"by": p.name})
        return await view(m)

    @api.get("/v1/manual/contracts/{symbol:path}")
    async def contract(symbol: str, _: Any = read) -> dict[str, Any]:
        m = book()
        try:
            s = await m.spec(symbol)
        except ConnectorError as e:
            raise HTTPException(404, str(e)) from None
        return {"symbol": s.symbol, "base": s.base, "contract_size": plain(s.contract_size), "lot_min": plain(s.lot_min),
                "lot_step": plain(s.lot_step), "own": symbol in m.book.contracts}  # fmt: skip

    @api.put("/v1/manual/contracts/{symbol:path}")
    async def set_contract(symbol: str, body: ContractBody, p: Any = settings) -> dict[str, Any]:
        m = book()
        try:
            await m.set_contract(symbol, Contract(**body.model_dump()))
        except (ManualError, ConnectorError) as e:
            raise HTTPException(409, str(e)) from None
        core.engine._specs.clear()  # sizes are worked out with the new contract from now on
        core.audit.append(AuditType.SETTING_CHANGED, "manual_contract", {"by": p.name, "symbol": symbol})
        return await view(m)
