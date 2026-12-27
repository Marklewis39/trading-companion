"""Copier (T19): mirrors a trader's positions into the PAPER account.

Every new trade goes through ``ExecutionEngine.submit`` with ``force_paper=True``: the risk manager, the news gate,
the kill switch and the STOP files all apply, and no real order can be sent from here. Rules:

- a failed read of the trader's account changes nothing, and a missing position counts as closed only once the
  platform's history confirms it (or it stays missing for several reads);
- a trade is entered at most once: it is written down before it is sent, and skipped trades are not retried;
- stops are mirrored only when they move closer; a trade without a stop gets one of our own;
- copying pauses when the trader starts a dangerous pattern, and stops (closing the copies) when the copied money
  has fallen by the user's limit.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import AwareDatetime, Field

from app.analysis.indicators.functions import atr as atr_of
from app.connectors.errors import ConnectorError
from app.copytrade import detectors as d
from app.copytrade.equity import build
from app.copytrade.intake import Snapshot, Source, SourceChanged
from app.copytrade.models import TraderHistory
from app.copytrade.sizing import MAX_TOTAL, CopySettings, NotCopied, copy_lots, part_to_close
from app.domain import Position, Quote, Side, SymbolSpec, Timeframe, price_pnl
from app.domain.base import MutableDomainModel
from app.domain.money import ZERO, price_round
from app.domain.symbols import canonical_symbol
from app.execution import ExecutionEngine, OrderState
from app.execution.management import Action
from app.risk import TradeRequest
from app.risk.guardrails import stop_change_error
from app.risk.ledger import PRACTICE

log = logging.getLogger("app.copier")
RETRY = timedelta(seconds=30)
WATCH_EVERY, WATCH_GAP = timedelta(days=1), timedelta(minutes=5)
RECENT = timedelta(days=30)
WATCHED = (d.martingale, d.grid, d.averaging_down, d.hidden_drawdown, d.leverage)
EVENTS, GONE_READS, GONE_UNCONFIRMED = 200, 2, 10
FAST_HOLD_HOURS = 5 / 60
CENT = Decimal("0.01")
Bars = dict[str, tuple[Any, int]]


class CopyError(Exception):
    """Why copying cannot start or change, in plain language."""


class CopyEvent(MutableDomainModel):
    at: AwareDatetime
    kind: Literal["copied", "skipped", "changed", "closed", "status"]
    text: str
    symbol: str = ""
    trader_price: Decimal | None = None
    our_price: Decimal | None = None
    cost: Decimal | None = None  # money lost (+) or gained (-) by entering at a different price


class Link(MutableDomainModel):
    """One trader position and our copy of it."""

    key: str  # the trader's position id
    side: Side
    src_open: Decimal
    src_base: Decimal  # the trader's size that our own ``base`` corresponds to
    src_now: Decimal
    src_stop: Decimal | None = None
    src_target: Decimal | None = None
    symbol: str  # our name for the market
    sent: AwareDatetime
    order: str = ""  # client order id
    dst: str = ""  # our position id; "" while not confirmed
    base: Decimal = ZERO
    shadow_left: Decimal = ZERO  # our size that is still open at the trader's own prices
    ours_open: bool = True
    missing: int = 0
    retry_at: AwareDatetime | None = None


class Copy(MutableDomainModel):
    id: str
    name: str
    trader_id: str
    account: str  # intake.account_ref
    status: Literal["active", "paused", "stopped"] = "active"
    reason: str = ""
    closing: bool = False  # stopped, and our copies still have to be closed
    started: AwareDatetime
    stopped: AwareDatetime | None = None
    currency: str
    money: Decimal  # set aside at the start
    peak: Decimal = ZERO  # best result so far
    realised: Decimal = ZERO  # finished trades
    result: Decimal = ZERO  # finished and open trades, at the last look
    shadow: Decimal = ZERO  # what the trader has closed, at the trader's own prices and our size
    slippage: Decimal = ZERO  # money lost by entering later than the trader
    copied: int = 0
    skipped: int = 0
    settings: CopySettings
    warnings: list[str] = Field(default_factory=list)
    links: list[Link] = Field(default_factory=list)
    seen: list[str] = Field(default_factory=list)  # open trader positions that are not copied
    existing: list[str] = Field(default_factory=list)  # open at the start, and wanted
    events: list[CopyEvent] = Field(default_factory=list)
    watched: AwareDatetime | None = None
    watch_text: str = ""

    @property
    def strategy_id(self) -> str:
        return f"copy:{self.id}"


class Copier:
    def __init__(
        self,
        engine: ExecutionEngine,
        folder: Path,
        source: Callable[[], Source | None],
        bars: Callable[[TraderHistory], Awaitable[Bars]] | None = None,
    ) -> None:
        self.engine, self.folder, self.source, self.bars = engine, folder, source, bars
        self.lock = asyncio.Lock()
        self.copies: dict[str, Copy] = {}
        self.trouble: dict[str, str] = {}  # why the trader's account cannot be read now
        self._watch_wanted: set[str] = set()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._saved: dict[str, str] = {}
        for p in sorted(folder.glob("*.json")) if folder.exists() else ():
            try:
                c = Copy.model_validate_json(p.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                log.warning("a saved copy could not be read: %s", p.name)
                continue
            self.copies[c.id] = c

    # ------------------------------------------------------------ bookkeeping

    def _now(self) -> datetime:
        return self.engine.clock()

    def _save(self, c: Copy) -> None:
        text = c.model_dump_json()
        if self._saved.get(c.id) == text:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / f"{c.id}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
        self._saved[c.id] = text

    def _event(self, c: Copy, kind: Any, text: str, symbol: str = "", **kw: Any) -> None:
        c.events.append(CopyEvent(at=self._now(), kind=kind, text=text, symbol=symbol, **kw))
        del c.events[:-EVENTS]

    def _status(self, c: Copy, status: Any, reason: str, audit: str) -> None:
        c.status, c.reason = status, reason
        self._event(c, "status", reason)
        self.engine.audit(audit, {"copy": c.id, "reason": reason})
        self._save(c)

    def get(self, copy_id: str) -> Copy:
        if copy_id not in self.copies:
            raise CopyError("No such copy")
        return self.copies[copy_id]

    # ------------------------------------------------------------ user actions

    async def start(
        self,
        card: dict[str, Any],
        settings: CopySettings,
        *,
        accept_unproven: bool = False,
        account: str = "",
    ) -> Copy:
        """``card``: a fresh T18 report on the account that is open now; ``account``: which one that was."""
        if card["verdict"] == "Avoid":
            raise CopyError(
                "This trader is rated Avoid. " + (card["reasons"] or ["Danger signs were found."])[0]
            )
        if card["verdict"] != "Copy" and not accept_unproven:
            raise CopyError("This trader is not proven yet. Confirm that you want to try anyway, on paper.")
        async with self.lock:
            src = self.source()
            if src is None:
                raise CopyError("No MetaTrader 5 account is connected, so there is nobody to follow.")
            try:
                snap = await src.read()
            except (ConnectorError, SourceChanged, TimeoutError) as e:
                raise CopyError(f"The trader's account could not be read: {e}") from e
            if account and snap.ref != account:
                raise CopyError("MetaTrader 5 switched to another account during the check. Try again.")
            running = [c for c in self.copies.values() if c.status != "stopped"]
            if any(c.account == snap.ref for c in running):
                raise CopyError("You already copy this account. Stop that copy first.")
            used = sum((c.settings.allocation for c in running), ZERO)
            if used + settings.allocation > MAX_TOTAL:
                raise CopyError(
                    f"All copied traders together may use {MAX_TOTAL:.0%} of the account, and {used:.0%} is in use."
                )
            ours = await self.engine.paper.account()
            now, keys, n = self._now(), [p.id for p in snap.positions], 1
            while f"{card['id']}-{n}" in self.copies:
                n += 1
            c = Copy(
                id=f"{card['id']}-{n}",
                name=card["name"],
                trader_id=card["id"],
                account=snap.ref,
                started=now,
                currency=ours.currency,
                money=(ours.equity * settings.allocation).quantize(CENT),
                settings=settings,
                warnings=start_warnings(card, settings, snap, ours.equity),
                seen=[] if settings.copy_existing else keys,
                existing=keys if settings.copy_existing else [],
                watched=now,
            )
            self.copies[c.id] = c
            left = f". Already open and left out: {len(keys)}" if c.seen else ""
            self._event(c, "status", f"Copying started on paper{left}")
            self.engine.audit(
                "copy_started",
                {"copy": c.id, "allocation": str(settings.allocation), "mode": settings.mode.value},
            )
            self._save(c)
            return c

    async def pause(self, copy_id: str) -> Copy:
        async with self.lock:
            c = self.get(copy_id)
            if c.status != "active":
                raise CopyError("This copy is not running")
            self._status(
                c, "paused", "Paused by you: no new trades, but open copies are still managed", "copy_paused"
            )
            return c

    async def resume(self, copy_id: str) -> Copy:
        """Trades the trader opened during the pause are not copied afterwards: they are too old by then."""
        async with self.lock:
            c = self.get(copy_id)
            if c.status != "paused":
                raise CopyError("This copy is not paused")
            c.watched = None  # check the trader again straight away
            self._status(c, "active", "Copying again", "copy_resumed")
            return c

    async def stop(self, copy_id: str, *, close: bool) -> Copy:
        """``close`` False: our copies stay open and keep their stops, but no longer follow the trader."""
        async with self.lock:
            c = self.get(copy_id)
            if c.status == "stopped" and not (close and c.links):
                raise CopyError("This copy has already stopped")
            self._stop(c, "Stopped by you" + (". Open copies are closed" if close and c.links else ""), close)
            await self._after_stop(c)
            await self._result(c)
            self._save(c)
            return c

    async def remove(self, copy_id: str) -> None:
        async with self.lock:
            c = self.get(copy_id)
            if c.status != "stopped" or c.links:
                raise CopyError("Stop this copy and let its trades close first")
            (self.folder / f"{c.id}.json").unlink(missing_ok=True)
            del self.copies[c.id]

    def _stop(self, c: Copy, why: str, close: bool) -> None:
        c.closing, c.stopped = close, c.stopped or self._now()
        self._status(c, "stopped", why, "copy_stopped")

    # ------------------------------------------------------------ the loop

    async def run(self, interval: float = 1.0) -> None:
        while True:
            for c in list(self.copies.values()):
                if c.status == "stopped" and not c.links:
                    continue
                try:
                    await self.poll(c)
                except Exception as e:  # one bad read must never stop the loop
                    log.warning("copier: %s", type(e).__name__)
                    self.trouble[c.id] = "The last look at the trader's account failed. Trying again."
                if self.watch_due(c) and (c.id not in self._tasks or self._tasks[c.id].done()):
                    self._tasks[c.id] = asyncio.create_task(self._watch_quietly(c))
            await asyncio.sleep(interval)

    async def poll(self, c: Copy) -> None:
        """One look at the trader: closes and changes first, then new trades, then the loss limit."""
        async with self.lock:
            if c.status == "stopped":
                await self._after_stop(c)
                await self._result(c)
                self._save(c)
                return
            snap = await self._read(c)
            await self._confirm_sent(c)
            if snap is not None:
                await self._mirror(c, snap)
                await self._result(c)
                if c.status == "active":
                    await self._enter_new(c, snap)
                open_now = {p.id for p in snap.positions}
                held = {ln.key for ln in c.links}
                c.seen = [k for k in c.seen if k in open_now]
                c.existing = [k for k in c.existing if k in open_now and k not in held and k not in c.seen]
            await self._result(c)
            c.peak = max(c.peak, c.result)
            if c.peak - c.result >= c.settings.max_drawdown * c.money:
                self._stop(c, f"Stopped: the copied money fell {c.peak - c.result:.2f} {c.currency} from its best point "
                              f"(your limit is {c.settings.max_drawdown:.0%} of {c.money:.2f})", close=True)  # fmt: skip
                await self._after_stop(c)
                await self._result(c)
            self._save(c)

    async def _read(self, c: Copy) -> Snapshot | None:
        src = self.source()
        if src is None:
            self.trouble[c.id] = "No MetaTrader 5 account is connected. Open copies keep their stops."
            return None
        try:
            snap = await src.read()
        except (ConnectorError, SourceChanged, TimeoutError):
            self.trouble[c.id] = (
                "The trader's account cannot be read right now. Open copies keep their stops."
            )
            return None
        if snap.ref != c.account:
            self.trouble[c.id] = (
                "MetaTrader 5 is logged in to another account. Log in to the trader's account to go on. "
                "Open copies keep their stops."
            )
            return None
        self.trouble.pop(c.id, None)
        return snap

    # ------------------------------------------------------------ open copies

    async def _mirror(self, c: Copy, snap: Snapshot) -> None:
        src = self.source()
        assert src is not None
        ours = {p.id: p for p in await self.engine.paper.positions()}
        theirs = {p.id: p for p in snap.positions}
        for ln in list(c.links):
            if not ln.dst:
                continue  # sent, not confirmed yet
            mine = ours.get(ln.dst)
            if mine is None and ln.ours_open:
                ln.ours_open = False
                self._event(c, "closed", "Our copy closed at its own stop or target", ln.symbol)
            p = theirs.get(ln.key)
            if p is not None and p.side is ln.side:
                ln.missing = 0
                if mine is not None:
                    await self._follow(c, ln, p, mine)
                else:
                    await self._shadow(c, ln, p.lots, None)
                continue
            price = await src.closed_at(ln.key) if p is None else None
            if p is None and price is None:
                ln.missing += 1
                if ln.missing < (GONE_UNCONFIRMED if src.confirms_closes else GONE_READS):
                    continue
            if mine is not None:
                out = await self._exit_price(ln)
                if not await self._act(ln, Action("close", mine.id, reason="The trader closed this trade")):
                    continue  # for example a closed market: try again shortly
                self._event(
                    c, "closed", "Closed with the trader", ln.symbol, trader_price=price, our_price=out
                )
            await self._shadow(c, ln, ZERO, price)
            await self._finish(c, ln)

    async def _follow(self, c: Copy, ln: Link, p: Position, mine: Position) -> None:
        if (
            p.lots > ln.src_now
        ):  # the trader added to the position: not copied, and the sizes are matched anew
            self._event(c, "skipped", "Not copied: the trader made this trade bigger", ln.symbol)
            c.skipped += 1
            ln.src_base, ln.src_now, ln.base, ln.shadow_left = p.lots, p.lots, mine.lots, mine.lots
        elif p.lots < ln.src_now:
            part = part_to_close(ln.base, mine.lots, ln.src_base, p.lots, await self._our_spec(ln.symbol))
            share = 1 - p.lots / ln.src_base
            if part > 0:
                act = Action("partial_close", mine.id, lots=part, reason="The trader closed a part")
                if not await self._act(ln, act):
                    return
                self._event(c, "changed", f"Closed {part} lots: the trader has closed {share:.0%}", ln.symbol)
            else:
                self._event(
                    c,
                    "changed",
                    f"The trader has closed {share:.0%}, but our copy is too small to split",
                    ln.symbol,
                )
            await self._shadow(c, ln, p.lots, None)
            ln.src_now = p.lots
        if p.stop_loss is not None and p.stop_loss not in (ln.src_stop, mine.stop_loss):
            if stop_change_error(mine, p.stop_loss) is not None:
                self._event(c, "changed", "The trader moved the stop further away. Ours stays", ln.symbol)
            else:
                act = Action("move_stop", mine.id, stop=p.stop_loss, reason="The trader moved the stop")
                if not await self._act(ln, act):
                    return
                self._event(c, "changed", f"Stop moved to {p.stop_loss}", ln.symbol)
        ln.src_stop = p.stop_loss
        if p.take_profit is not None and p.take_profit not in (ln.src_target, mine.take_profit):
            act = Action("set_target", mine.id, target=p.take_profit, reason="The trader moved the target")
            if not await self._act(ln, act):
                return
            self._event(c, "changed", f"Target moved to {p.take_profit}", ln.symbol)
        ln.src_target = p.take_profit

    async def _act(self, ln: Link, a: Action) -> bool:
        now = self._now()
        if ln.retry_at is not None and now < ln.retry_at:
            return False
        try:
            ok = await self.engine.apply(a, paper=True)
        except ConnectorError:
            ok = False
        ln.retry_at = None if ok else now + RETRY
        return ok

    async def _shadow(self, c: Copy, ln: Link, src_left: Decimal, price: Decimal | None) -> None:
        """Books the part the trader has closed at the trader's own prices, at our size."""
        part = ln.shadow_left - min(ln.base * src_left / ln.src_base, ln.shadow_left)
        if part <= 0:
            return
        out = price if price is not None else await self._exit_price(ln)
        if out is not None:
            with contextlib.suppress(ValueError, KeyError):
                spec = await self._our_spec(ln.symbol)
                c.shadow += price_pnl(spec, ln.side, part, ln.src_open, out, c.currency, self.engine.risk.fx)
        ln.shadow_left -= part

    async def _finish(self, c: Copy, ln: Link) -> None:
        c.realised += await self._net(ln)
        c.links.remove(ln)

    async def _after_stop(self, c: Copy) -> None:
        """Closes our copies, or (``closing`` False) waits until their own stops or targets close them."""
        await self._confirm_sent(c)
        ours = {p.id for p in await self.engine.paper.positions()}
        for ln in [x for x in c.links if x.dst]:
            if ln.dst in ours:
                out = await self._exit_price(ln)
                if not c.closing or not await self._act(
                    ln, Action("close", ln.dst, reason="Copying stopped")
                ):
                    continue
                self._event(c, "closed", "Closed because copying stopped", ln.symbol, our_price=out)
            await self._shadow(c, ln, ZERO, None)
            await self._finish(c, ln)

    # ------------------------------------------------------------ new trades

    async def _enter_new(self, c: Copy, snap: Snapshot) -> None:
        known = {ln.key for ln in c.links} | set(c.seen)
        for p in sorted(snap.positions, key=lambda p: (p.open_time, p.id)):
            if p.id in known:
                continue
            if any(q.id != p.id and q.symbol == p.symbol and q.side is p.side for q in snap.positions):
                self._watch_wanted.add(c.id)  # several at once: perhaps a grid
            try:
                await self._enter(c, p, snap)
            except NotCopied as e:
                c.seen.append(p.id)
                c.skipped += 1
                self._event(c, "skipped", f"Not copied: {e}", p.symbol, trader_price=p.open_price)
                self.engine.audit("copy_skipped", {"copy": c.id, "symbol": p.symbol, "reason": str(e)})
            self._save(c)

    async def _enter(self, c: Copy, p: Position, snap: Snapshot) -> None:
        s, now, sign = c.settings, self._now(), p.side.sign
        age = (now - p.open_time).total_seconds()
        if p.id not in c.existing and abs(age) > s.max_age:
            raise NotCopied(f"it was opened {_ago(age)} ago, and the limit is {s.max_age} seconds")
        spec, quote = await self._market(p.symbol)
        src = self.source()
        src_spec = await src.spec(p.symbol) if src is not None else None
        if src_spec is None:
            raise NotCopied("the trader's contract size for this market is not known")
        atr = await self._atr(spec)
        entry = quote.ask if p.side is Side.BUY else quote.bid
        if (entry - p.open_price) * sign > s.max_worse_atr * atr:
            raise NotCopied(
                f"the price has moved too far since the trader got in ({p.open_price} to {entry})"
            )
        stop = p.stop_loss
        if stop is None:
            stop = price_round(entry - s.synthetic_stop_atr * atr * sign, spec.tick_size)
        if stop <= 0 or (entry - stop) * sign <= 0:
            raise NotCopied("the price is already past the stop")
        req = TradeRequest(symbol=spec.symbol, side=p.side, stop=stop, target=p.take_profit, origin=c.strategy_id,
                           strategy_id=c.strategy_id)  # fmt: skip
        equity = (await self.engine.paper.account()).equity
        with self.engine.risk.ledger.book(PRACTICE):
            fraction = self.engine.risk.risk_fraction(req)
        try:
            lots, note = copy_lots(
                s, src_lots=p.lots, src_spec=src_spec, src_equity=snap.account.equity,
                src_ccy=snap.account.currency, dst_spec=spec, allocated=c.money + c.result, ccy=c.currency,
                entry=entry, stop=stop, own_stop=p.stop_loss is not None, fx=self.engine.risk.fx,
                limit=equity * fraction * Decimal("0.98"),  # room for the next tick
            )  # fmt: skip
        except (ValueError, KeyError) as e:
            raise NotCopied("there is no exchange rate for this market yet") from e
        if p.stop_loss is None:
            note = f"the trader has no stop, so ours is at {stop}" + (f"; {note}" if note else "")
        ln = Link(key=p.id, side=p.side, src_open=p.open_price, src_base=p.lots, src_now=p.lots, src_stop=p.stop_loss,
                  src_target=p.take_profit, symbol=spec.symbol, sent=now, base=lots, shadow_left=lots)  # fmt: skip
        c.links.append(ln)
        self._save(c)  # written down first: a crash while sending can never lead to a second copy
        order = await self.engine.submit(req.model_copy(update={"lots": lots}), force_paper=True)
        ln.order = order.client_order_id
        if order.state is OrderState.UNKNOWN:
            return  # _confirm_sent finds out
        if order.state is not OrderState.FILLED or order.position_id is None:
            c.links.remove(ln)
            raise NotCopied("; ".join(order.reasons) or "the order was refused")
        self._filled(c, ln, order.position_id, order.fill_price or entry, spec, note)

    def _filled(
        self, c: Copy, ln: Link, position: str, price: Decimal, spec: SymbolSpec, note: str = ""
    ) -> None:
        ln.dst = position
        cost = ZERO
        with contextlib.suppress(ValueError, KeyError):  # positive: we paid more, or sold for less
            cost = price_pnl(spec, ln.side, ln.base, ln.src_open, price, c.currency, self.engine.risk.fx)
        c.slippage += cost
        c.copied += 1
        text = f"{'Bought' if ln.side is Side.BUY else 'Sold'} {ln.base} lots" + (f": {note}" if note else "")
        self._event(
            c, "copied", text, ln.symbol, trader_price=ln.src_open, our_price=price, cost=cost.quantize(CENT)
        )
        self.engine.audit(
            "copy_filled", {"copy": c.id, "symbol": ln.symbol, "lots": str(ln.base), "position_id": position}
        )

    async def _confirm_sent(self, c: Copy) -> None:
        """A copy that was sent but not confirmed (timeout, or the app closed): look for it, never send it again."""
        for ln in [x for x in c.links if not x.dst]:
            taken = {x.dst for x in c.links if x.dst}
            for p in await self.engine.paper.positions():
                same = (
                    p.origin == c.strategy_id
                    and p.symbol == ln.symbol
                    and p.side is ln.side
                    and p.id not in taken
                )
                if p.client_order_id == ln.order if ln.order else same:
                    self._filled(
                        c,
                        ln,
                        p.id,
                        p.open_price,
                        await self._our_spec(p.symbol),
                        "found after an interruption",
                    )
                    break
            else:
                if self._now() - ln.sent > RETRY:
                    c.links.remove(ln)
                    c.seen.append(ln.key)
                    c.skipped += 1
                    self._event(c, "skipped", "Not copied: the order never reached the account", ln.symbol)

    # ------------------------------------------------------------ market data

    async def _our_spec(self, symbol: str) -> SymbolSpec:
        return next(s for s in await self.engine.paper.list_symbols() if s.symbol == symbol)

    async def _market(self, symbol: str) -> tuple[SymbolSpec, Quote]:
        paper: Any = self.engine.paper
        specs: list[SymbolSpec] = await paper.list_symbols()
        want = canonical_symbol(symbol)
        spec = next((s for s in specs if s.symbol == symbol), None) or next(
            (s for s in specs if canonical_symbol(s.symbol) == want), None
        )
        if spec is None:
            raise NotCopied("this market is not available on your account")
        if hasattr(paper, "track"):  # the live feed prices a market only once it is in use
            paper.track(spec.symbol)
            with contextlib.suppress(ConnectorError):
                await paper.refresh()
        try:
            return spec, await paper.quote(spec.symbol)
        except ConnectorError as e:
            raise NotCopied("there is no price for this market right now") from e

    async def _atr(self, spec: SymbolSpec) -> Decimal:
        """Usual hourly movement (ATR 14 on closed H1 candles)."""
        now = self._now()
        bars = []
        with contextlib.suppress(ConnectorError):
            bars = await self.engine.paper.get_bars(spec.symbol, Timeframe.H1, now - timedelta(days=12), now)
        bars = [b for b in bars if b.complete]
        if len(bars) >= 20:
            h, lo, cl = ([float(getattr(b, k)) for b in bars] for k in ("high", "low", "close"))
            a = float(atr_of(h, lo, cl)[-1])
            if a > 0:
                return Decimal(repr(a))
        raise NotCopied("there are too few recent candles to judge the price and the stop")

    async def _exit_price(self, ln: Link) -> Decimal | None:
        try:
            q = await self.engine.paper.quote(ln.symbol)
        except ConnectorError:
            return None
        return q.bid if ln.side is Side.BUY else q.ask

    # ------------------------------------------------------------ results

    async def _net(self, ln: Link) -> Decimal:
        deals = await self.engine.paper.history(
            ln.sent - timedelta(minutes=5), self._now() + timedelta(days=1)
        )
        return sum((x.net for x in deals if x.position_id == ln.dst), ZERO)

    async def _result(self, c: Copy) -> None:
        total = c.realised
        ours = {p.id: p for p in await self.engine.paper.positions()}
        for ln in [x for x in c.links if x.dst]:
            total += await self._net(ln)
            p = ours.get(ln.dst)
            out = await self._exit_price(ln) if p is not None else None
            if p is not None and out is not None:
                with contextlib.suppress(ValueError, KeyError):
                    spec = await self._our_spec(p.symbol)
                    total += price_pnl(
                        spec, p.side, p.lots, p.open_price, out, c.currency, self.engine.risk.fx
                    )
        c.result = total

    # ------------------------------------------------------------ danger watch

    def watch_due(self, c: Copy) -> bool:
        if c.status != "active" or c.id in self.trouble:
            return False
        age = self._now() - c.watched if c.watched is not None else WATCH_EVERY
        return age >= WATCH_EVERY or (c.id in self._watch_wanted and age >= WATCH_GAP)

    async def _watch_quietly(self, c: Copy) -> None:
        try:
            await self.watch(c)
        except Exception as e:
            log.warning("copier: danger check failed: %s", type(e).__name__)
            c.watched = self._now() - WATCH_EVERY + WATCH_GAP  # again in five minutes
            c.watch_text = "The last danger check failed. Trying again in a few minutes."

    async def watch(self, c: Copy) -> None:
        """Repeats the T18 danger checks on the trader's recent trades, and pauses when one is clearly positive."""
        src = self.source()
        if src is None or (await src.read()).ref != c.account:
            return
        h = await src.record()
        if (await src.read()).ref != c.account:
            return  # switched meanwhile: that history may be someone else's
        self._watch_wanted.discard(c.id)
        c.watched = self._now()
        part = recent(h, min(c.started, self._now() - RECENT)) if h is not None else None
        bad: list[d.Finding] = []
        c.watch_text = "No recent trades to check."
        if part is not None:
            bars = await self.bars(part) if self.bars is not None else {}
            bad = await asyncio.to_thread(dangers, part, bars)
            c.watch_text = f"Trades checked for danger signs: {len(part.trades)}. " + (
                "Danger found." if bad else "None found."
            )
        async with self.lock:
            if bad and c.status == "active":
                self._status(
                    c,
                    "paused",
                    f"Paused: the trader's style has become dangerous. {bad[0].text}",
                    "copy_danger",
                )
            self._save(c)


def recent(h: TraderHistory, since: datetime) -> TraderHistory | None:
    """The part of a history that starts at ``since``, with the balance the account had by then."""
    trades = [t for t in h.trades if t.opened >= since]
    start = h.start_balance + sum(f.amount for f in h.flows if f.time < since)
    start += sum(t.net for t in h.trades if t.opened < since and t.closed is not None)
    flows = [f for f in h.flows if f.time >= since]
    if not trades or start + sum(f.amount for f in flows) <= 0:
        return None
    return h.model_copy(update={"trades": trades, "flows": flows, "start_balance": max(start, 0.0)})


def dangers(h: TraderHistory, bars: Bars) -> list[d.Finding]:
    """Short histories: only checks that need several trades to speak up are used here."""
    ctx = d.Context(h, build(h, bars))
    found = [check(ctx) for check in WATCHED]
    return sorted((f for f in found if f.level == "red"), key=lambda f: -f.score)


def start_warnings(card: dict[str, Any], s: CopySettings, snap: Snapshot, equity: Decimal) -> list[str]:
    out = []
    hold = card["metrics"].get("avg_hold_hours")
    if hold is not None and hold < FAST_HOLD_HOURS:
        out.append(
            "This trader holds trades for less than 5 minutes on average. Copies come too late to earn the same."
        )
    if card["verdict"] == "Copy" and float(s.allocation) > card["copy"]["share"]:
        out.append(f"The report suggests at most {card['copy']['share']:.0%} of the account for this trader.")
    follows = equity * s.allocation * s.multiplier
    if s.mode.value != "fixed" and snap.account.currency == "USD" and follows * 20 < snap.account.equity:
        out.append(
            "The trader's account is far larger than your share, so many copies may fall below the smallest size."
        )
    return out


def _ago(seconds: float) -> str:
    s = abs(int(seconds))
    return f"{s} seconds" if s < 120 else f"{s // 60} minutes" if s < 7200 else f"{s // 3600} hours"


def view(c: Copy, trouble: str = "") -> dict[str, Any]:
    """What the screen shows."""
    return {
        "id": c.id, "name": c.name, "trader_id": c.trader_id, "status": c.status, "reason": c.reason, "trouble": trouble,
        "started": c.started.isoformat(), "currency": c.currency, "money": str(c.money), "result": str(c.result.quantize(CENT)),
        "finished_result": str(c.realised.quantize(CENT)), "trader_result": str(c.shadow.quantize(CENT)),
        "slippage": str(c.slippage.quantize(CENT)), "copied": c.copied, "skipped": c.skipped, "open": len(c.links),
        "warnings": c.warnings, "watch": c.watch_text, "settings": c.settings.model_dump(mode="json"),
        "events": [e.model_dump(mode="json") for e in reversed(c.events[-60:])],
    }  # fmt: skip
