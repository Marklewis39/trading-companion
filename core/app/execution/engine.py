"""Execution engine (T17): turns risk-approved trades into orders exactly once, in the mode the user chose,
and keeps the app's view of positions identical to the platform's.

Safety rules:
- one ``client_order_id`` per order, reused on every retry; after a timeout the platform is ASKED first and
  the order is only resent when the platform answered and has no trace of it (never double-fire);
- every position gets its stop on the platform; if the stop can't be set, the position is closed;
- a ``STOP`` file in the data folder blocks new entries; ``STOP_ALL`` also closes app-managed positions;
- unexplained differences with the platform pause Auto mode and raise an alert.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.connectors.base import Connector
from app.connectors.errors import ConnectionLost, ConnectorError
from app.data.live import SpreadTracker
from app.domain import (
    AutonomyLevel,
    DealKind,
    OrderIntent,
    OrderStatus,
    OrderType,
    Position,
    Side,
    SymbolSpec,
    Timeframe,
)
from app.domain.sizing import money_at_risk
from app.journal.trades import SignalRecord, TradeJournal, trade_from_deals
from app.risk import MarketContext, RiskManager, TradeRequest
from app.risk.ledger import PRACTICE
from app.strategies.status import StatusStore

from .audit import pre_send_audit
from .management import Action
from .orders import TERMINAL, ManagedOrder, OrderState
from .permissions import PermissionStore
from .shadow import ShadowLog
from .store import OrderStore

AuditFn = Callable[[str, dict[str, Any]], None]
START_SMALL_TRADES = 20
FAST = (Timeframe.M1, Timeframe.M5, Timeframe.M15)
START_SMALL_RISK = Decimal("0.0025")


class AuditTrail:
    """In-memory audit log; T20 replaces it with the persistent, tamper-evident one."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, event: str, data: dict[str, Any]) -> None:
        self.events.append((event, data))

    def names(self) -> list[str]:
        return [e for e, _ in self.events]


@dataclass
class ReconcileReport:
    adopted: list[str] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    resolved_unknown: list[str] = field(default_factory=list)
    mismatches: list[str] = field(default_factory=list)
    stop_all_closed: list[str] = field(default_factory=list)


@dataclass
class ExecutionEngine:
    live: Connector | None
    paper: Connector
    risk: RiskManager
    permissions: PermissionStore
    data_dir: Path
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    audit: AuditFn = field(default_factory=AuditTrail)
    spreads: SpreadTracker | None = None
    journal: TradeJournal | None = None
    strategy_status: StatusStore | None = (
        None  # T12: library/user strategies stay on paper until T14 approves them
    )
    approval_ttl: timedelta = timedelta(seconds=120)
    approval_drift_atr: Decimal = Decimal("0.25")
    send_timeout: float = 10.0
    max_attempts: int = 3
    orders: dict[str, ManagedOrder] = field(default_factory=dict)
    # T25: reasons to send nothing to the connected account for now (system check after an update, lost connection).
    # Practice trades, closing trades and the kill switch are not affected.
    holds: dict[str, str] = field(default_factory=dict)
    stop_dirs: tuple[Path, ...] = ()  # more folders where a STOP file counts
    store: OrderStore | None = None  # T26: open orders and watched positions survive a restart
    shadow: ShadowLog | None = (
        None  # T26: what the connected account would have done with each practice trade
    )
    # T23: may this user trade 1 to 15 minute candles outside the practice account? None = no such rule (backtests)
    fast_trading_ok: Callable[[], bool] | None = None
    # may strategies that are not approved yet trade the connected account while it is a demo account?
    demo_strategies: Callable[[], bool] = lambda: False
    live_account: str = "live"  # whose orders and positions ``store`` keeps
    _tracked: dict[str, dict[str, Position]] = field(default_factory=lambda: {"live": {}, "paper": {}})
    _at_approval: dict[str, set[str]] = field(default_factory=dict)
    _specs: dict[str, SymbolSpec] = field(default_factory=dict)
    _planned_risk: dict[str, Decimal] = field(default_factory=dict)
    _planned_risk_pct: dict[str, Decimal] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.store is None:
            return
        for venue, account in self._venues():
            self._tracked[venue] = self.store.load_positions(account)
            for o, risk, pct in self.store.load_orders(account):
                if o.state in (OrderState.CREATED, OrderState.RISK_APPROVED):
                    continue  # the app stopped before anything was sent
                if (
                    o.state is OrderState.SENDING
                ):  # it stopped in the middle of sending: ask the platform, never resend
                    o.move(OrderState.UNKNOWN, self.clock(), "the app stopped while sending")
                self.orders[o.client_order_id] = o
                if risk is not None:
                    self._planned_risk[o.client_order_id] = risk
                if pct is not None:
                    self._planned_risk_pct[o.client_order_id] = pct
        remember = getattr(self.live, "remember", None)
        if remember is not None:
            remember([o.client_order_id for o in self.orders.values() if not o.paper])

    def _venues(self) -> list[tuple[str, str]]:
        return [("paper", "paper"), *([("live", self.live_account)] if self.live is not None else [])]

    def _remember(self, order: ManagedOrder) -> None:
        if self.store is not None:
            self.store.save_order("paper" if order.paper else self.live_account, order,
                                  self._planned_risk.get(order.client_order_id),
                                  self._planned_risk_pct.get(order.client_order_id))  # fmt: skip

    def _remember_positions(self) -> None:
        if self.store is not None:
            for venue, account in self._venues():
                self.store.save_positions(account, self._tracked[venue])

    # ---------------------------------------------------------------- helpers

    def _conn(self, paper: bool) -> Connector:
        if paper:
            return self.paper
        if self.live is None:
            raise RuntimeError("no live account connected")
        return self.live

    def stop_file(self) -> str | None:
        """'STOP_ALL', 'STOP' or None."""
        for name in ("STOP_ALL", "STOP"):
            if any((d / name).exists() for d in (self.data_dir, *self.stop_dirs)):
                return name
        return None

    async def _spec(self, conn: Connector, symbol: str) -> SymbolSpec:
        if symbol not in self._specs:
            for s in await conn.list_symbols():
                self._specs[s.symbol] = s
        if symbol not in self._specs:
            raise KeyError(f"unknown symbol {symbol}")
        return self._specs[symbol]

    def _is_demo(self) -> bool:
        return getattr(self.live, "is_demo", False) is True

    def account_id(self, paper: bool) -> str:
        return PRACTICE if paper else self.live_account

    def _start_small(self) -> Decimal | None:
        """The first trades with real money risk at most 0.25% each, whatever the settings allow (T26)."""
        if not getattr(self.live, "is_real", False):
            return None
        done = sum(1 for t in self.journal.trades() if "real" in t.tags) if self.journal is not None else 0
        return START_SMALL_RISK if done < START_SMALL_TRADES else None

    async def _context(self, conn: Connector, symbol: str) -> MarketContext:
        spec = await self._spec(conn, symbol)
        quote, account, positions = await asyncio.gather(conn.quote(symbol), conn.account(), conn.positions())
        specs = {p.symbol: await self._spec(conn, p.symbol) for p in positions}
        med = self.spreads.median(symbol) if self.spreads else None
        return MarketContext(account=account, spec=spec, quote=quote, now=self.clock(), positions=positions,
                             specs=specs, spread_median=med)  # fmt: skip

    def _log(self, event: str, order: ManagedOrder | None = None, **data: Any) -> None:
        if order is not None:
            data = {
                "client_order_id": order.client_order_id,
                "symbol": order.intent.symbol,
                "state": order.state.value,
            } | data
            self._remember(order)
        self.audit(event, data)

    # ---------------------------------------------------------------- submit

    async def _submit(self, req: TradeRequest, *, planned_entry: Decimal | None = None, timeframe: Timeframe | None = None,
                     signal_bar_close: datetime | None = None, tradable_from: datetime | None = None,
                     force_paper: bool = False) -> ManagedOrder:  # fmt: skip
        now = self.clock()
        # "Paper-trade it" is always allowed: it never touches the real account
        mode = AutonomyLevel.PAPER if force_paper else self.permissions.effective(req.strategy_id)
        gate = self.strategy_status
        held_back = (mode is not AutonomyLevel.PAPER and gate is not None and gate.governs(req.strategy_id)
                     and not gate.live_allowed(str(req.strategy_id), req.symbol))  # fmt: skip
        demo_ok = self.demo_strategies() and self._is_demo()
        if held_back and not demo_ok:
            mode = AutonomyLevel.PAPER  # not approved by the validation lab: paper only
        too_fast = (mode is not AutonomyLevel.PAPER and req.strategy_id is not None and timeframe in FAST
                    and self.fast_trading_ok is not None and not self.fast_trading_ok())  # fmt: skip
        if too_fast and not demo_ok:
            mode = AutonomyLevel.PAPER
        demo_only = demo_ok and (held_back or too_fast)
        paper = mode is AutonomyLevel.PAPER
        conn = self._conn(paper)
        ctx = await self._context(conn, req.symbol)
        self.risk.cap = None if paper else self._start_small()
        decision = self.risk.evaluate(req, ctx)
        lots = decision.lots if decision.lots > 0 else ctx.spec.lot_min
        intent = decision.intent or OrderIntent(symbol=req.symbol, side=req.side, lots=lots, stop_loss=req.stop,
                                                take_profit=req.target, origin=req.strategy_id or req.origin)  # fmt: skip
        ref = ctx.quote.ask if req.side is Side.BUY else ctx.quote.bid
        order = ManagedOrder(intent=intent, mode=mode, paper=paper, created_at=now, strategy_id=req.strategy_id,
                             p_win=req.p_win, p_win_by=req.p_win_by, p_target=req.p_target,
                             wide_stop_ok=req.wide_stop_ok, demo_only=demo_only,
                             planned_entry=planned_entry or ref, atr=req.atr, timeframe=timeframe,
                             signal_bar_close=signal_bar_close, tradable_from=tradable_from, approved_lots=decision.lots or None,
                             warnings=[*decision.warnings, *([f"Strategy {req.strategy_id} is not approved by the "
                                       f"validation lab yet: {'demo account' if demo_only else 'paper trade'} only"] if held_back else []),
                                       *(["Trading on 1 to 15 minute candles is for experienced users after 30 days of "
                                          f"paper trading: {'demo account' if demo_only else 'paper trade'} only"] if too_fast else [])])  # fmt: skip
        self.orders[order.client_order_id] = order
        self._log("order_created", order, mode=mode.value, origin=intent.origin)
        stop = self.stop_file()
        if stop is not None:
            order.reasons = [f"Emergency {stop} file is present: no new trades"]
            order.move(OrderState.REJECTED, now, order.reasons[0])
            self._log("order_rejected", order, reasons=order.reasons)
            return order
        if not decision.approved:
            order.reasons = [r.text for r in decision.reasons]
            order.move(OrderState.REJECTED, now, "; ".join(order.reasons))
            self._log("order_rejected", order, reasons=order.reasons)
            return order
        order.move(OrderState.RISK_APPROVED, now)
        self._at_approval[order.client_order_id] = {p.id for p in ctx.positions}
        if mode is AutonomyLevel.SUGGEST:
            order.move(OrderState.SUGGESTED, now, "shown to the user; nothing sent")
            self._log("order_suggested", order)
            return order
        if mode is AutonomyLevel.APPROVE:
            order.approval_expires_at = now + self.approval_ttl
            order.move(OrderState.AWAITING_APPROVAL, now)
            self._log("approval_requested", order, expires_at=order.approval_expires_at.isoformat())
            return order
        await self._send(order)
        return order

    # ---------------------------------------------------------------- approval

    async def submit(self, req: TradeRequest, *, planned_entry: Decimal | None = None, timeframe: Timeframe | None = None,
                     signal_bar_close: datetime | None = None, tradable_from: datetime | None = None,
                     force_paper: bool = False) -> ManagedOrder:  # fmt: skip
        order = await self._submit(
            req,
            planned_entry=planned_entry,
            timeframe=timeframe,
            signal_bar_close=signal_bar_close,
            tradable_from=tradable_from,
            force_paper=force_paper,
        )
        self._journal_signal(order)
        return order

    async def approve(self, client_order_id: str) -> ManagedOrder:
        order = await self._approve(client_order_id)
        self._journal_signal(order)
        return order

    def _journal_signal(self, order: ManagedOrder) -> None:
        """Every idea goes in the journal, taken or not, with all its reasons."""
        if self.journal is None:
            return
        i = order.intent
        taken = order.state in (OrderState.FILLED, OrderState.ACKED, OrderState.CLOSED)
        reasons = list(order.reasons) or (
            [order.history[-1].note] if not taken and order.history and order.history[-1].note else []
        )
        self.journal.record_signal(SignalRecord(id=order.client_order_id, at=order.created_at, symbol=i.symbol, side=i.side,
                                                strategy=order.strategy_id or "manual", taken=taken, reasons=reasons,
                                                entry=order.planned_entry, stop=i.stop_loss, target=i.take_profit))  # fmt: skip

    async def _approve(self, client_order_id: str) -> ManagedOrder:
        order = self.orders[client_order_id]
        now = self.clock()
        if order.state is not OrderState.AWAITING_APPROVAL:
            raise ValueError(f"order is {order.state.value}, not waiting for approval")
        if order.approval_expires_at is not None and now >= order.approval_expires_at:
            order.move(OrderState.EXPIRED, now, "approval came too late")
            self._log("approval_expired", order)
            return order
        conn = self._conn(order.paper)
        ctx = await self._context(conn, order.intent.symbol)
        ref = ctx.quote.ask if order.intent.side is Side.BUY else ctx.quote.bid
        if (
            order.atr is not None
            and order.planned_entry is not None
            and abs(ref - order.planned_entry) > self.approval_drift_atr * order.atr
        ):
            order.move(OrderState.EXPIRED, now, f"price moved from {order.planned_entry} to {ref}")
            self._log("approval_expired", order, reason="price moved")
            return order
        i = order.intent
        self.risk.cap = None if order.paper else self._start_small()
        fresh = self.risk.evaluate(
            TradeRequest(
                symbol=i.symbol,
                side=i.side,
                stop=i.stop_loss,
                target=i.take_profit,
                lots=i.lots,
                entry=i.price,
                order_type=i.type,
                origin=i.origin,
                strategy_id=order.strategy_id,
                atr=order.atr,
                wide_stop_ok=order.wide_stop_ok,
            ),
            ctx,
        )
        if not fresh.approved:
            order.reasons = [r.text for r in fresh.reasons]
            order.move(
                OrderState.REJECTED, now, "risk check failed with fresh prices: " + "; ".join(order.reasons)
            )
            self._log("order_rejected", order, reasons=order.reasons)
            return order
        self._log("order_approved_by_user", order)
        await self._send(order)
        return order

    def cancel(self, client_order_id: str, note: str = "cancelled by the user") -> ManagedOrder:
        order = self.orders[client_order_id]
        order.move(OrderState.CANCELLED, self.clock(), note)
        self._log("order_cancelled", order, note=note)
        self._journal_signal(order)
        return order

    async def cancel_pending(self, client_order_id: str, note: str) -> bool:
        """Take back an order that waits at the platform for its price."""
        o = self.orders[client_order_id]
        if o.state is not OrderState.ACKED or o.order_id is None:
            return False
        if not (await self._conn(o.paper).cancel(o.order_id)).ok:
            return False  # filled a moment ago: the next reconcile picks it up
        o.move(OrderState.CANCELLED, self.clock(), note)
        self._log("order_cancelled", o, note=note)
        return True

    def expire_approvals(self) -> list[str]:
        now = self.clock()
        gone = []
        for o in self.orders.values():
            if (
                o.state is OrderState.AWAITING_APPROVAL
                and o.approval_expires_at
                and now >= o.approval_expires_at
            ):
                o.move(OrderState.EXPIRED, now, "not approved in time")
                self._log("approval_expired", o)
                self._journal_signal(o)
                gone.append(o.client_order_id)
        return gone

    # ---------------------------------------------------------------- sending

    async def _send(self, order: ManagedOrder) -> None:
        if self.holds and not order.paper:
            order.reasons = list(self.holds.values())
            order.move(OrderState.REJECTED, self.clock(), "; ".join(order.reasons))
            self._log("order_rejected", order, reasons=order.reasons)
            return
        conn = self._conn(order.paper)
        ctx = await self._context(conn, order.intent.symbol)
        if (
            order.demo_only and not self._is_demo()
        ):  # another account may be logged in since the order was made
            order.reasons = ["This strategy is not approved: it may trade a demo account only"]
            order.move(OrderState.REJECTED, self.clock(), order.reasons[0])
            self._log("order_rejected", order, reasons=order.reasons)
            return
        problems = pre_send_audit(
            order, ctx.spec, ctx.quote, ctx.account, ctx.positions, self.clock(),
            settings=self.risk.settings, correlations=self.risk.correlations,
            positions_at_approval=self._at_approval.get(order.client_order_id, set()),
            kill_switch=self.risk.ledger.state.kill_switch, connected=conn.connected, spread_median=ctx.spread_median,
        )  # fmt: skip
        if problems:
            order.reasons = problems
            order.move(OrderState.REJECTED, self.clock(), "pre-send audit: " + "; ".join(problems))
            self._log("presend_audit_failed", order, problems=problems)
            return
        i = order.intent
        if i.stop_loss is not None:
            entry = order.planned_entry or (ctx.quote.ask if i.side is Side.BUY else ctx.quote.bid)
            with contextlib.suppress(Exception):
                self._planned_risk[order.client_order_id] = money_at_risk(
                    ctx.spec, i.lots, entry, i.stop_loss, ctx.account.currency, self.risk.fx
                )
                if ctx.account.equity > 0:  # T30: the coach checks risk per trade (challenges, debriefs)
                    self._planned_risk_pct[order.client_order_id] = (
                        self._planned_risk[order.client_order_id] / ctx.account.equity
                    )
        order.move(OrderState.SENDING, self.clock())
        while order.attempts < self.max_attempts:
            order.attempts += 1
            self._log("order_sending", order, attempt=order.attempts)
            try:
                ack = await asyncio.wait_for(conn.place(order.intent), self.send_timeout)
            except (TimeoutError, ConnectionLost) as e:
                order.move(OrderState.UNKNOWN, self.clock(), f"no answer: {e or 'timeout'}")
                self._log("order_unknown", order, error=str(e))
                found = await self._lookup(conn, order)
                if found is None:  # the platform could not be asked: do NOT resend, reconcile later
                    return
                if found:
                    await self._after_fill(conn, order)
                    return
                order.move(
                    OrderState.SENDING,
                    self.clock(),
                    "platform has no trace of it: resending with the same id",
                )
                continue
            except ConnectorError as e:
                order.reasons = [str(e)]
                order.move(OrderState.REJECTED, self.clock(), str(e))
                self._log("order_rejected", order, error=str(e))
                return
            if not ack.ok:
                order.reasons = [ack.message or str(ack.error)]
                order.move(OrderState.REJECTED, self.clock(), order.reasons[0])
                self._log("order_rejected", order, error=order.reasons[0])
                return
            order.order_id, order.position_id, order.fill_price = (
                ack.order_id,
                ack.position_id,
                ack.fill_price,
            )
            if ack.status is OrderStatus.FILLED or (
                order.intent.type is OrderType.MARKET and ack.position_id
            ):
                order.move(OrderState.FILLED, self.clock())
                await self._after_fill(conn, order)
            else:
                order.move(OrderState.ACKED, self.clock())
                self._log("order_acked", order)
            return
        self._log("order_unknown_gave_up", order, attempts=order.attempts)

    async def _lookup(self, conn: Connector, order: ManagedOrder) -> bool | None:
        """Ask the platform about ``order`` by client id. True: it exists (state updated); False: no trace;
        None: the platform could not be asked."""
        try:
            positions, orders = await asyncio.gather(conn.positions(), conn.orders())
        except (ConnectorError, TimeoutError):
            return None
        coid = order.client_order_id
        for p in positions:
            if p.client_order_id == coid:
                order.position_id, order.fill_price = p.id, p.open_price
                order.move(OrderState.FILLED, self.clock(), "found on the platform after a timeout")
                self._log("order_found_after_timeout", order)
                return True
        for o in orders:
            if o.client_order_id == coid:
                order.order_id = o.id
                order.move(OrderState.ACKED, self.clock(), "pending order found after a timeout")
                return True
        return False

    async def _after_fill(self, conn: Connector, order: ManagedOrder) -> None:
        """Make sure the platform holds the stop; close the position if it can't (no naked trades)."""
        self.risk.record_opened(self.clock(), account_id=self.account_id(order.paper))
        self._log("order_filled", order, position_id=order.position_id, price=str(order.fill_price))
        if order.position_id is None or order.state is not OrderState.FILLED:
            return
        pos = next((p for p in await conn.positions() if p.id == order.position_id), None)
        if pos is None:
            return
        self._tracked["paper" if order.paper else "live"][pos.id] = pos
        self._remember_positions()
        if order.paper and self.shadow is not None and self.live is not None:
            self.shadow.watch(self.live, order)
        if pos.stop_loss is not None or order.intent.stop_loss is None:
            return
        try:
            ack = await conn.modify(
                pos.id, stop_loss=order.intent.stop_loss, take_profit=order.intent.take_profit
            )
            ok = ack.ok
        except ConnectorError:
            ok = False
        if ok:
            self._log("stop_attached", order)
            return
        with contextlib.suppress(ConnectorError):
            await conn.close(pos.id)
        self._log("naked_position_closed", order, position_id=pos.id)

    # ---------------------------------------------------------------- trade management

    async def apply(self, action: Action, paper: bool = False) -> bool:
        from app.risk.guardrails import stop_change_error

        conn = self._conn(paper)
        pos = next((p for p in await conn.positions() if p.id == action.position_id), None)
        if pos is None:
            return False
        if action.kind == "move_stop":
            err = stop_change_error(pos, action.stop)
            if err:
                self._log("stop_change_refused", None, position_id=pos.id, reason=err)
                return False
            ack = await conn.modify(pos.id, stop_loss=action.stop, take_profit=pos.take_profit)
        elif action.kind == "set_target":
            ack = await conn.modify(pos.id, take_profit=action.target)
        elif action.kind == "partial_close":
            ack = await conn.close(pos.id, action.lots)
        else:
            ack = await conn.close(pos.id)
        self._log(f"managed_{action.kind}", None, position_id=pos.id, reason=action.reason, ok=ack.ok)
        return ack.ok

    # ---------------------------------------------------------------- reconciliation

    async def reconcile(self, paper: bool = False) -> ReconcileReport:
        conn = self._conn(paper)
        venue = "paper" if paper else "live"
        rep = ReconcileReport()
        now = self.clock()
        stop = self.stop_file()
        for o in [o for o in self.orders.values() if o.state is OrderState.UNKNOWN and o.paper == paper]:
            found = await self._lookup(conn, o)
            if found:
                rep.resolved_unknown.append(o.client_order_id)
                await self._after_fill(conn, o)
            elif found is False:
                o.move(OrderState.REJECTED, now, "never reached the platform")
                rep.resolved_unknown.append(o.client_order_id)
        try:
            positions = await conn.positions()
        except ConnectorError:
            return rep
        await self._follow_pending(conn, positions, paper)
        tracked = self._tracked[venue]
        ours = {o.client_order_id: o for o in self.orders.values() if o.paper == paper}
        # by position id as well: MetaTrader 5 gives back only a short tag, which means nothing after a restart
        our_positions = {o.position_id for o in ours.values() if o.position_id}
        live_ids = {p.id for p in positions}
        for p in positions:
            if p.id not in tracked:
                tracked[p.id] = p
                if p.client_order_id not in ours and p.id not in our_positions:
                    rep.adopted.append(p.id)
                    self._log(
                        "position_adopted",
                        None,
                        position_id=p.id,
                        symbol=p.symbol,
                        note="opened outside the app: risk-counted as manual",
                    )
            else:
                tracked[p.id] = p
        gone = [pid for pid in tracked if pid not in live_ids]
        if gone:
            history = []
            # from the oldest closed position's open: a trade held for weeks still counts its entry, swaps and fees
            since = min(
                [now - timedelta(days=7), *(tracked[pid].open_time - timedelta(minutes=1) for pid in gone)]
            )
            try:
                history = await conn.history(since, now + timedelta(minutes=1))
            except ConnectorError:
                gone = []  # the deals could not be read: these stay tracked and are looked up again next time
            for pid in gone:
                deals = [d for d in history if d.position_id == pid]
                old = tracked.pop(pid)
                if deals:
                    net = sum((d.net for d in deals), Decimal(0))
                    rep.closed.append(pid)
                    self.risk.record_closed(net, now, account_id=self.account_id(paper))
                    self._log(
                        "position_closed_by_platform",
                        None,
                        position_id=pid,
                        symbol=old.symbol,
                        net=str(net),
                        client_order_id=old.client_order_id,
                    )
                    owner = next((o for o in ours.values() if o.position_id == pid), None)
                    if owner is not None and owner.state is OrderState.FILLED:
                        owner.move(OrderState.CLOSED, now)
                    self._journal_trade(old, deals, owner, venue)
                else:
                    rep.mismatches.append(pid)
                    self._log(
                        "reconcile_mismatch",
                        None,
                        position_id=pid,
                        note="position vanished without a closing deal",
                    )
        if rep.mismatches and not paper:
            self.permissions.pause_auto(
                "platform and app disagree about open positions: check before resuming"
            )
            self._log("auto_paused", None, reason="reconciliation mismatch")
        if stop == "STOP_ALL":
            for p in positions:
                if p.client_order_id in ours or p.id in our_positions:
                    with contextlib.suppress(ConnectorError):
                        if (await conn.close(p.id)).ok:
                            rep.stop_all_closed.append(p.id)
            if rep.stop_all_closed:
                self._log("stop_all_closed", None, positions=rep.stop_all_closed)
        for o in ours.values():
            self._remember(o)
        self._remember_positions()
        return rep

    async def _follow_pending(self, conn: Connector, positions: Sequence[Position], paper: bool) -> None:
        """Pending orders the platform has filled, cancelled or let expire since the last look."""
        waiting = [o for o in self.orders.values() if o.state is OrderState.ACKED and o.paper == paper]
        if not waiting:
            return
        try:
            open_ids = {w.id for w in await conn.orders()}
        except ConnectorError:
            return
        for o in waiting:
            p = next(
                (p for p in positions if p.client_order_id == o.client_order_id or p.id == o.order_id), None
            )
            if p is not None:
                o.position_id, o.fill_price = p.id, p.open_price
                o.move(OrderState.FILLED, self.clock(), "the pending order was filled")
                await self._after_fill(conn, o)
            elif o.order_id not in open_ids:
                if await self._filled_and_closed(conn, o):
                    continue
                o.move(OrderState.CANCELLED, self.clock(), "no longer waiting at the platform")
                self._log("order_cancelled", o, note="no longer waiting at the platform")

    async def _filled_and_closed(self, conn: Connector, o: ManagedOrder) -> bool:
        """A pending order can fill AND hit its stop between two looks. Its deals tell; then it is journalled."""
        try:
            deals = await conn.history(
                o.created_at - timedelta(minutes=1), self.clock() + timedelta(minutes=1)
            )
        except ConnectorError:
            return False
        e = next(
            (d for d in deals if d.order_id == o.order_id and d.kind is DealKind.ENTRY and d.position_id),
            None,
        )
        if e is None or e.position_id is None or e.price is None:
            return False
        i = o.intent
        o.position_id, o.fill_price = e.position_id, e.price
        o.move(OrderState.FILLED, self.clock(), "the pending order was filled and closed again")
        self.risk.record_opened(self.clock(), account_id=self.account_id(o.paper))
        self._log("order_filled", o, position_id=o.position_id, price=str(e.price))
        self._tracked["paper" if o.paper else "live"][e.position_id] = Position(
            id=e.position_id, symbol=i.symbol, side=i.side, lots=e.lots or i.lots, open_price=e.price, open_time=e.time,
            stop_loss=i.stop_loss, take_profit=i.take_profit, client_order_id=o.client_order_id,
        )  # fmt: skip
        return True

    def _journal_trade(
        self, position: Position, deals: list[Any], owner: ManagedOrder | None, venue: str = "live"
    ) -> None:
        if self.journal is None:
            return
        try:
            if owner is None:
                rec = trade_from_deals(position, deals)
            else:
                rec = trade_from_deals(
                    position, deals, strategy=owner.strategy_id or "manual", planned_entry=owner.planned_entry,
                    planned_stop=owner.intent.stop_loss, planned_target=owner.intent.take_profit,
                    planned_risk=self._planned_risk.get(owner.client_order_id), rationale=list(owner.warnings),
                )  # fmt: skip
                rec = rec.model_copy(
                    update={"predicted_p_win": owner.p_win, "predicted_p_target": owner.p_target}
                )
                if owner.p_win_by:
                    rec.tags["p_win_by"] = owner.p_win_by
                pct = self._planned_risk_pct.get(owner.client_order_id)
                if pct is not None:
                    rec.tags["risk_pct"] = str(pct.quantize(Decimal("0.0001")))
                rec.tags["origin"] = owner.intent.origin
                planned = owner.intent.stop_loss
                final = position.stop_loss
                if planned is not None and (final is None or (final < planned if position.side is Side.BUY
                                                              else final > planned)):  # fmt: skip
                    rec.tags["stop_moved"] = (
                        "wider"  # moved away from the entry (e.g. by hand in the terminal)
                    )
        except ValueError:
            return
        if venue == "live" and getattr(self.live, "is_real", False):
            rec.tags["real"] = "yes"  # real money, not a demo account
        rec.tags.setdefault("venue", venue)  # T14 compares paper and live results with the backtest
        self.journal.record_trade(rec)
        self._debrief(rec)

    def _debrief(self, rec: Any) -> None:
        """T30: the debrief card is made at once, next to the journal entry (well inside the 5-second target)."""
        if self.journal is None:
            return
        from app.coach.debrief import debrief_dict, make_debrief

        with contextlib.suppress(Exception):  # a debrief must never break trade handling
            recent = self.journal.trades(start=rec.opened_at - timedelta(days=1), end=rec.closed_at)
            d = make_debrief(rec, [t for t in recent if t.position_id != rec.position_id], now=self.clock())
            self.journal.record_debrief(rec.position_id, rec.closed_at, debrief_dict(d))

    async def run(self, interval: float = 5.0) -> None:
        """Reconcile every ``interval`` seconds, expire approvals and watch the STOP files."""
        while True:
            self.expire_approvals()
            with contextlib.suppress(Exception):
                await self.reconcile(paper=True)
            if self.live is not None:
                with contextlib.suppress(Exception):
                    await self.reconcile(paper=False)
            await asyncio.sleep(interval)

    def open_orders(self) -> list[ManagedOrder]:
        return [o for o in self.orders.values() if o.state not in TERMINAL]
