"""Runs the strategies the user switched on (T26): at every candle close, the tested rules decide, on live data.

It is the live twin of the backtester: the same ``runner.run`` makes the signals, the same risk manager sizes them and
the same execution engine sends them. What happens with a signal depends on the permission mode: a practice trade in
Paper, a card in Approve, a trade in Auto. Strategies without an approval from the validation lab stay in the practice
account in every mode. Nothing runs until the user adds it, and a late start never acts on an old candle.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.analysis.mtf import STACKS, stack_for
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
GRACE = timedelta(seconds=3)  # the candle's last ticks arrive first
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
        return {"running": rows,
                "choices": [{"id": c.id, "name": c.name, "timeframes": sorted(c.timeframes), "markets": sorted(c.asset_classes)}
                            for c in REGISTRY.values() if c.kind == "strategy"]}  # fmt: skip

    # ------------------------------------------------------------ the loop

    async def run(self, interval: float = 2.0) -> None:
        while True:
            for job in list(self.jobs):
                try:
                    await self.step(job)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # one broken market must not stop the others
                    log.warning("%s: %s", job.key, type(e).__name__)
                    self.last[job.key] = f"Skipped a candle: {e}"[:200]
            await asyncio.sleep(interval)

    async def step(self, job: Job) -> list[ManagedOrder]:
        """Acts once per closed candle."""
        now = self.plans.clock()
        tf = job.timeframe
        conn, _ = self.plans.conn()
        symbol = await self.plans.resolve(conn, job.symbol)
        last = self.seen.get(job.key)
        if last is not None and now < last + tf.delta + GRACE:
            return []
        recent = [
            b
            for b in await conn.get_bars(symbol, tf, now - tf.delta * 6 - timedelta(days=4), now)
            if b.complete
        ]
        if not recent or now < recent[-1].ts_close + GRACE:
            return []
        closed = recent[-1].ts_close
        if last == closed:
            return []
        self.seen[job.key] = closed
        if now - closed > late_after(tf):
            self.last[job.key] = (
                f"The candle of {closed:%d %b %H:%M} UTC closed before the bot was watching: not traded."
            )
            return []
        spec = next(s for s in await conn.list_symbols() if s.symbol == symbol)
        bars = [b for b in await conn.get_bars(symbol, tf, now - tf.delta * BARS * 2 - timedelta(days=7), now)
                if b.complete][-BARS:]  # fmt: skip
        if len(bars) < MIN_BARS:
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

        f, res = await asyncio.to_thread(think)
        return await self._act(job, spec, f, res, closed)

    def _mine(self, job: Job, symbol: str) -> list[ManagedOrder]:
        return [o for o in self.plans.engine.orders.values() if o.strategy_id == job.strategy
                and o.intent.symbol == symbol and o.timeframe is job.timeframe and o.state in OPEN]  # fmt: skip

    async def _act(
        self, job: Job, spec: SymbolSpec, f: Features, res: RunResult, closed: datetime
    ) -> list[ManagedOrder]:
        """Exits first, then waiting orders that ran out, then one new entry: the order the backtest uses."""
        engine = self.plans.engine
        fresh = [s for s in res.signals if s.at == f.n - 1]
        expired = {t.signal.time for t in res.trades if t.reason == "expired"}
        done = []
        for o in self._mine(job, spec.symbol):
            if any(s.kind == "exit" for s in fresh) and o.state is OrderState.FILLED and o.position_id:
                if await engine.apply(Action("close", o.position_id, reason="strategy exit"), paper=o.paper):
                    done.append("closed a trade: the strategy's exit rule fired")
            elif (
                o.state is OrderState.ACKED
                and (o.signal_bar_close in expired or any(s.kind == "exit" for s in fresh))
                and await engine.cancel_pending(o.client_order_id, "the strategy's waiting order ran out")
            ):
                done.append("took back a waiting order")
        out: list[ManagedOrder] = []
        for s in [s for s in fresh if s.kind == "entry"][:1]:
            if self._mine(job, spec.symbol):
                done.append("a signal came, but this strategy still has a trade here")
                break
            order = await self._enter(job, spec, f, s, closed)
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
        self, job: Job, spec: SymbolSpec, f: Features, s: Signal, closed: datetime
    ) -> ManagedOrder | None:
        (kept,), _ = self.plans.probabilities(f, spec, [s], combine([s]))
        if kept.skip_reason:
            return None
        kind = OrderType(s.order_type)
        atr = float(f.ind("atr", 14)[-1])
        req = TradeRequest(
            symbol=spec.symbol, side=Side(s.side), stop=price(s.stop, spec) if s.stop else None,
            target=price(s.targets[0], spec) if s.targets else None,
            entry=None if kind is OrderType.MARKET else price(s.entry, spec), order_type=kind, origin="strategy",
            strategy_id=job.strategy, atr=price(atr, spec) if atr > 0 else None, wide_stop_ok=True,
            p_win=kept.p_win.point if kept.p_win is not None else None, p_win_by=job.strategy if kept.p_win is not None else None,
        )  # fmt: skip
        return await self.plans.engine.submit(req, timeframe=job.timeframe, signal_bar_close=s.time or closed)
