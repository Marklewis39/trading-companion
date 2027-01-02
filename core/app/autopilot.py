"""Runs the strategies the user switched on (T26): at every candle close, the tested rules decide, on live data.

It is the live twin of the backtester: the same ``runner.run`` makes the signals, the same risk manager sizes them and
the same execution engine sends them. What happens with a signal depends on the permission mode: a practice trade in
Paper, a card in Approve, a trade in Auto. Strategies without an approval from the validation lab stay in the practice
account in every mode. Nothing runs until the user adds it, and a late start never acts on an old candle.
"""

from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.analysis.mtf import STACKS, stack_for
from app.connectors.errors import ConnectorError
from app.data.frames import bars_to_frame
from app.domain import OrderType, Side, SwapMode, SymbolSpec, Timeframe
from app.execution import Action, ManagedOrder, OrderState
from app.risk import TradeRequest
from app.strategies import REGISTRY, Features, Signal
from app.strategies.base import RunResult
from app.strategies.ensemble import combine
from app.strategies.runner import run as run_rules

if TYPE_CHECKING:
    from app.api.glue import PlanService

log = logging.getLogger("app.autopilot")
BARS = 1500
MIN_BARS = 300
HISTORY = 500  # enough for a strategy's own state (as ``runner.latest``)
FRESH = timedelta(minutes=1)  # an older price means the market is shut or very quiet
GRACE = timedelta(
    seconds=3
)  # the candle's last ticks arrive first; a connector may need less (``bar_grace``)
OPEN = (
    OrderState.FILLED,
    OrderState.ACKED,
    OrderState.AWAITING_APPROVAL,
    OrderState.SENDING,
    OrderState.UNKNOWN,
)


@dataclass(frozen=True)
class Job:
    strategy: str
    symbol: str  # as the user wrote it; matched to the broker's name
    timeframe: Timeframe

    @property
    def key(self) -> str:
        return f"{self.strategy}|{self.symbol}|{self.timeframe.value}"


class JobError(ValueError):
    pass


def late_after(tf: Timeframe) -> timedelta:
    """A signal is only good close to the candle's end: 5% of the candle, at least a minute."""
    return max(timedelta(minutes=1), tf.delta / 20)


def stay_awake(on: bool = True) -> None:
    """Hold Windows awake: a sleeping PC trades nothing. The screen may still turn off."""
    if sys.platform == "win32":
        # ES_CONTINUOUS | ES_SYSTEM_REQUIRED: Windows 11 on battery slept through the one-off form
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)


def price(x: float, spec: SymbolSpec) -> Decimal:
    return (Decimal(repr(float(x))) / spec.tick_size).quantize(Decimal(1)) * spec.tick_size


@dataclass
class Autopilot:
    plans: PlanService
    path: Path | None = None
    jobs: list[Job] = field(default_factory=list)
    seen: dict[str, datetime] = field(default_factory=dict)  # job -> close time of the last candle acted on
    last: dict[str, str] = field(default_factory=dict)  # job -> what happened there, in plain words

    def __post_init__(self) -> None:
        if self.path is not None and self.path.exists():
            try:
                rows = json.loads(self.path.read_text(encoding="utf-8"))
                self.jobs = [Job(r["strategy"], r["symbol"], Timeframe(r["timeframe"])) for r in rows
                             if r["strategy"] in REGISTRY]  # fmt: skip
            except (ValueError, KeyError, TypeError):
                log.warning("autopilot.json is unreadable: no strategy runs until you add it again")

    def _save(self) -> None:
        if self.path is not None:
            rows = [
                {"strategy": j.strategy, "symbol": j.symbol, "timeframe": j.timeframe.value}
                for j in self.jobs
            ]
            self.path.write_text(json.dumps(rows, indent=2), encoding="utf-8")

    async def add(self, strategy: str, symbol: str, tf: Timeframe) -> Job:
        cls = REGISTRY.get(strategy)
        if cls is None or cls.kind != "strategy":
            raise JobError("This strategy cannot run by itself.")
        conn, _ = self.plans.conn()
        name = await self.plans.resolve(conn, symbol)
        spec = next(s for s in await conn.list_symbols() if s.symbol == name)
        if not spec.tradable:
            raise JobError(f"Your broker takes no new trades on {name}. It may have another name for this market: "
                           "show that one in MetaTrader's Market Watch, then add it here.")  # fmt: skip
        if not cls().applies(spec.asset_class.value, tf.value):
            raise JobError(f"{cls.name} was not made for {symbol} on {tf.value}.")
        job = Job(strategy, symbol, tf)
        if job not in self.jobs:
            self.jobs.append(job)
            self._save()
        return job

    def remove(self, key: str) -> bool:
        """Stops new trades. An open trade keeps its stop and target at the broker."""
        left = [j for j in self.jobs if j.key != key]
        changed = len(left) != len(self.jobs)
        self.jobs = left
        if changed:
            self._save()
        return changed

    def view(self) -> dict[str, Any]:
        store = self.plans.engine.strategy_status
        rows = []
        for j in self.jobs:
            approved = store is not None and store.live_allowed(j.strategy, j.symbol)
            rows.append({"key": j.key, "strategy": j.strategy, "name": REGISTRY[j.strategy].name, "symbol": j.symbol,
                         "timeframe": j.timeframe.value, "approved": approved,
                         "last": self.last.get(j.key, "Waiting for the next candle to close.")})  # fmt: skip
        e = self.plans.engine
        return {"running": rows,
                "demo": {"on": e.demo_strategies(), "available": getattr(e.live, "is_demo", False) is True,
                         "mode": e.permissions.effective(None).value},
                "choices": [{"id": c.id, "name": c.name, "timeframes": sorted(c.timeframes), "markets": sorted(c.asset_classes)}
                            for c in REGISTRY.values() if c.kind == "strategy"]}  # fmt: skip

    # ------------------------------------------------------------ the loop

    def pause(self, why: str) -> None:
        """Say why nothing runs, instead of "waiting for the next candle"."""
        self.last = {j.key: why for j in self.jobs}

    async def run(self, interval: float = 1.0) -> None:
        while True:
            stay_awake(bool(self.jobs))
            for job in list(self.jobs):
                before = self.last.get(job.key)
                try:
                    await self.step(job)
                    if self.last.get(job.key) != before:  # also "no signal": the night must be readable
                        log.warning("%s: %s", job.key, self.last[job.key])
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # one broken market must not stop the others
                    log.warning("%s: %s", job.key, type(e).__name__)
                    self.last[job.key] = f"Skipped a candle: {e}"[:200]
            await asyncio.sleep(interval)

    async def step(self, job: Job) -> list[ManagedOrder]:
        """Acts once per closed candle."""
        now = self.plans.clock()
        t0 = time.perf_counter()
        tf = job.timeframe
        conn, _ = self.plans.conn()
        grace = getattr(conn, "bar_grace", GRACE)
        last = self.seen.get(job.key)
        if last is not None and now < last + tf.delta + grace:
            return []  # asked every second for every job: nothing may be read before this line
        symbol = await self.plans.resolve(conn, job.symbol)
        track = getattr(self.plans.engine.paper, "track", None)
        if track is not None:
            # also when it is not on the watchlist, and for trades at the broker: these quotes give their currency rates
            track(symbol)
        recent = [
            b
            for b in await conn.get_bars(symbol, tf, now - tf.delta * 6 - timedelta(days=4), now)
            if b.complete
        ]
        if not recent or now < recent[-1].ts_close + grace:
            return []
        closed = recent[-1].ts_close
        if last == closed:
            return []
        opened = await self._opened(conn, symbol, closed, now)
        if opened is None:
            self.last[job.key] = (
                f"The candle of {closed:%d %b %H:%M} UTC has closed. Waiting for the next price to act on it."
            )
            return []
        self.seen[job.key] = closed
        late = now - opened > late_after(tf)
        if late:
            self.last[job.key] = (
                f"The candle of {closed:%d %b %H:%M} UTC closed before the bot was watching: not traded."
            )
            if last is not None and not self._mine(job, symbol):
                return []  # else: a trade may have missed its exit, or the first real signal would wait for compiling
        spec = next(s for s in await conn.list_symbols() if s.symbol == symbol)
        bars = [b for b in await conn.get_bars(symbol, tf, now - tf.delta * BARS * 2 - timedelta(days=7), now)
                if b.complete][-BARS:]  # fmt: skip
        if len(bars) < MIN_BARS:
            if late:
                return []
            self.last[job.key] = f"Not enough price history yet ({len(bars)} candles)."
            return []
        frame = bars_to_frame(bars)
        layers = await self.plans.frames(conn, symbol, STACKS[stack_for(tf)], now, {tf: frame})
        cal = self.plans.calendar
        events = cal.for_symbol(symbol, now - timedelta(days=30), now + timedelta(days=1)) if cal else []

        def think() -> tuple[Features, RunResult]:
            swap = (
                (float(spec.swap_long), float(spec.swap_short))
                if spec.swap_mode is not SwapMode.NONE
                else None
            )
            f = Features(spec.symbol, tf.value, frame, digits=spec.digits, asset_class=spec.asset_class.value, events=events,
                         higher={k: v for k, v in layers.items() if k is not tf}, swap=swap)  # fmt: skip
            return f, run_rules(REGISTRY[job.strategy](), f, start=f.n - HISTORY)

        t1 = time.perf_counter()
        f, res = await asyncio.to_thread(think)
        t2 = time.perf_counter()
        out = await self._act(job, spec, f, res, closed, opened, late=late)
        if out:  # kept in the log: a slow order must be explainable afterwards
            t3 = time.perf_counter()
            log.warning("%s: order done %.1f s after the candle closed (waited %.1f, prices %.1f, strategy %.1f, order %.1f)",
                        job.key, (now - closed).total_seconds() + t3 - t0, (now - closed).total_seconds(), t1 - t0, t2 - t1, t3 - t2)  # fmt: skip
        return out

    async def _opened(self, conn: Any, symbol: str, closed: datetime, now: datetime) -> datetime | None:
        """When the market first traded after the candle closed; None while it has not. Indices and gold stop for an hour
        exactly at the daily close, and everything stops at the weekend: the signal then waits for the first price,
        which is also where the backtest fills it."""
        try:
            q = await conn.quote(symbol)
        except ConnectorError:
            return None
        if q.ts < closed or now - q.ts > FRESH:
            return None
        try:
            first = await conn.get_bars(symbol, Timeframe.M1, closed, now)
        except ConnectorError:
            return closed
        start: datetime = first[0].ts_open if first else q.ts  # else: only just opened
        return start

    def _mine(self, job: Job, symbol: str) -> list[ManagedOrder]:
        return [o for o in self.plans.engine.orders.values() if o.strategy_id == job.strategy
                and o.intent.symbol == symbol and o.timeframe is job.timeframe and o.state in OPEN]  # fmt: skip

    async def _act(
        self, job: Job, spec: SymbolSpec, f: Features, res: RunResult, closed: datetime, opened: datetime,
        *, late: bool = False,
    ) -> list[ManagedOrder]:  # fmt: skip
        """Exits first, then waiting orders that ran out, then one new entry: the order the backtest uses.
        Exits also count when they came while the app was off; an entry is never taken late."""
        engine = self.plans.engine
        fresh = [s for s in res.signals if s.at == f.n - 1]
        expired = {t.signal.time for t in res.trades if t.reason == "expired"}
        ended = {t.signal.time for t in res.trades if t.reason == "exit signal"} - {None}
        leave = any(s.kind == "exit" for s in fresh)
        done = []
        for o in self._mine(job, spec.symbol):
            if (leave or o.signal_bar_close in ended) and o.state is OrderState.FILLED and o.position_id:
                if await engine.apply(Action("close", o.position_id, reason="strategy exit"), paper=o.paper):
                    done.append("closed a trade: the strategy's exit rule fired")
            elif (
                o.state is OrderState.ACKED
                and (leave or o.signal_bar_close in expired | ended)
                and await engine.cancel_pending(o.client_order_id, "the strategy's waiting order ran out")
            ):
                done.append("took back a waiting order")
        out: list[ManagedOrder] = []
        if late:
            if done:
                self.last[job.key] = f"{closed:%d %b %H:%M} UTC: " + "; ".join(done)
            return out
        for s in [s for s in fresh if s.kind == "entry"][:1]:
            if self._mine(job, spec.symbol):
                done.append("a signal came, but this strategy still has a trade here")
                break
            order = await self._enter(job, spec, f, s, closed, opened)
            if order is None:
                done.append("a signal came, but its chance of winning is below what the costs need")
                break
            out.append(order)
            done.append(
                f"{s.side} signal: {'; '.join(order.reasons) if order.reasons else order.state.value.replace('_', ' ')}"
            )
        self.last[job.key] = f"{closed:%d %b %H:%M} UTC: " + ("; ".join(done) if done else "no signal.")
        return out

    async def _enter(
        self, job: Job, spec: SymbolSpec, f: Features, s: Signal, closed: datetime, opened: datetime
    ) -> ManagedOrder | None:
        store = self.plans.engine.strategy_status
        tested = (
            store is None or not store.governs(job.strategy) or store.live_allowed(job.strategy, spec.symbol)
        )
        (kept,), _ = self.plans.probabilities(f, spec, [s], combine([s]), journal=tested)
        if kept.skip_reason and tested:
            return (
                None  # an unapproved strategy only practises: every signal counts, or its record says nothing
            )
        kind = OrderType(s.order_type)
        atr = float(f.ind("atr", 14)[-1])
        req = TradeRequest(
            symbol=spec.symbol, side=Side(s.side), stop=price(s.stop, spec) if s.stop else None,
            target=price(s.targets[0], spec) if s.targets else None,
            entry=None if kind is OrderType.MARKET else price(s.entry, spec), order_type=kind, origin="strategy",
            strategy_id=job.strategy, atr=price(atr, spec) if atr > 0 else None, wide_stop_ok=True,
            p_win=kept.p_win.point if kept.p_win is not None else None, p_win_by=job.strategy if kept.p_win is not None else None,
        )  # fmt: skip
        return await self.plans.engine.submit(
            req, timeframe=job.timeframe, signal_bar_close=s.time or closed, tradable_from=opened
        )
