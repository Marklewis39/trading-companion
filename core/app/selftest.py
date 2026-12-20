"""Built-in system check (T25): the whole pipeline on a made-up market, in a throw-away folder.

Data → strategy → risk → pre-send audit → paper broker → journal, plus the STOP files, the connection, the clock and
the news calendar. It never touches the user's data and never sends anything to a real or demo account. It runs from
Settings, from ``app-core --selftest``, and by itself after every update: until it passes, orders to a connected
account are held back (``ExecutionEngine.hold``).

It checks that the system works. It says nothing about whether a strategy makes money.
"""

from __future__ import annotations

import asyncio
import math
import random
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

NOTE = "This checks that the system works. It says nothing about whether a strategy makes money."
BARS = 3000
CALENDAR_STALE = timedelta(days=3)
TUESDAY = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)  # a moment when every made-up market is open


@dataclass
class Stage:
    id: str
    name: str
    status: str  # "pass" | "warn" | "fail"
    detail: str
    ms: int = 0


@dataclass
class Report:
    stages: list[Stage] = field(default_factory=list)
    at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def ok(self) -> bool:
        return all(s.status != "fail" for s in self.stages)

    def view(self) -> dict[str, Any]:
        return {"ok": self.ok, "at": self.at.isoformat(), "note": NOTE,
                "stages": [{"id": s.id, "name": s.name, "status": s.status, "detail": s.detail} for s in self.stages]}  # fmt: skip

    def text(self) -> str:
        rows = [f"[{s.status.upper():4}] {s.name}: {s.detail} ({s.ms} ms)" for s in self.stages]
        return "\n".join([*rows, "All checks passed." if self.ok else "SOMETHING FAILED.", NOTE])


class CheckError(Exception):
    """A stage did not do what it should; the text says what, in plain words."""


def synthetic_market(bars: int = BARS, seed: int = 25) -> pd.DataFrame:
    """Made-up daily gold prices with trends in them, always the same for the same seed."""
    rng = random.Random(seed)
    t, price = datetime(2012, 1, 2, tzinfo=UTC), 1500.0
    rows: list[dict[str, Any]] = []
    while len(rows) < bars:
        if t.weekday() < 5:
            drift = 0.0012 * math.sin(len(rows) / 55)
            close = price * math.exp(drift + rng.gauss(0, 0.007))
            hi = max(price, close) * (1 + abs(rng.gauss(0, 0.003)))
            lo = min(price, close) * (1 - abs(rng.gauss(0, 0.003)))
            rows.append({"ts_open": t, "open": round(price, 2), "high": round(hi, 2), "low": round(lo, 2),
                         "close": round(close, 2), "tick_volume": 100})  # fmt: skip
            price = close
        t += timedelta(days=1)
    return pd.DataFrame(rows)


def _data() -> str:
    df = synthetic_market()
    if len(df) != BARS or not df["ts_open"].is_monotonic_increasing or df.isna().any().any():
        raise CheckError("the made-up market has gaps or is out of order")
    if not bool(((df["high"] >= df[["open", "close"]].max(axis=1)) & (df["low"] <= df[["open", "close"]].min(axis=1))).all()):  # fmt: skip
        raise CheckError("a candle's high or low does not fit its open and close")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        path = Path(tmp) / "bars.parquet"
        df.to_parquet(path, index=False, compression="zstd")
        if len(pd.read_parquet(path)) != BARS:
            raise CheckError("stored prices came back incomplete")
    return f"{BARS} candles made, stored and read back"


def _strategy() -> str:
    from app.api.devserver import demo_symbols
    from app.domain import Timeframe
    from app.lab.backtest.engine import BacktestConfig, Market, run_backtest
    from app.strategies.library.trend import TurtleBreakout

    gold = demo_symbols()[0][0]
    res = run_backtest(
        TurtleBreakout(),
        Market(gold, synthetic_market()),
        BacktestConfig(Timeframe.D1, start_balance=Decimal(100_000)),
    )
    if not res.signals or not res.trades:
        raise CheckError(f"{res.signals} signals and {len(res.trades)} trades; there should be some of both")
    return f"{res.signals} signals led to {len(res.trades)} simulated trades"


async def _order(tmp: Path, out: dict[str, str]) -> None:
    """One practice trade from idea to journal, one that risk must refuse, one that a STOP file must refuse."""
    from app.api.devserver import build
    from app.domain import Side
    from app.execution import OrderState
    from app.execution.management import Action
    from app.risk import TradeRequest

    core, _ = build(tmp, seed=25, at=TUESDAY)
    e = core.engine
    await e.paper.connect()
    try:
        sym = "EURUSD.m"
        ask = (await e.paper.quote(sym)).ask
        req = TradeRequest(
            symbol=sym, side=Side.BUY, stop=ask - Decimal("0.00500"), target=ask + Decimal("0.01000")
        )
        huge = await e.submit(req.model_copy(update={"lots": Decimal(40)}), force_paper=True)
        if huge.state is not OrderState.REJECTED:
            raise CheckError("risk|a trade far above the risk limit was not refused")
        bare = await e.submit(req.model_copy(update={"stop": None, "target": None}), force_paper=True)
        if bare.state is not OrderState.REJECTED:
            raise CheckError("risk|a trade without a stop-loss was not refused")
        out["risk"] = "a trade that was far too big and one without a stop-loss were refused"

        good = await e.submit(req, force_paper=True)
        if good.state is not OrderState.FILLED or good.position_id is None:
            raise CheckError(
                f"broker|a normal practice trade was not filled: {'; '.join(good.reasons) or good.state.value}"
            )
        (pos,) = await e.paper.positions()
        if pos.stop_loss is None:
            raise CheckError("broker|the practice trade has no stop-loss at the broker")
        await e.apply(Action("close", pos.id, reason="system check"), paper=True)
        if await e.paper.positions():
            raise CheckError("broker|the practice trade did not close")
        out["broker"] = f"{good.intent.lots} lots passed the pre-send audit, were filled and closed"

        await e.reconcile(paper=True)
        if len(core.journal.trades()) != 1:
            raise CheckError("journal|the closed trade is missing from the journal")
        if core.audit.verify() is not None:
            raise CheckError("journal|the audit log's chain is broken")
        out["journal"] = "the trade is in the journal and the audit log is intact"

        (tmp / "STOP").touch()
        stopped = await e.submit(req, force_paper=True)
        if stopped.state is not OrderState.REJECTED:
            raise CheckError("stop|a trade went through although a STOP file was present")
        out["stop"] = "a STOP file blocks new trades"
    finally:
        for db in (core.journal.db, core.audit.db, core.vault.db, e.permissions.db, e.risk.ledger.db):
            db.close()


PIPELINE = (("risk", "Risk limits"), ("broker", "Pre-send audit and practice broker"),
            ("journal", "Journal and audit log"), ("stop", "Emergency stop file"))  # fmt: skip


def _pipeline() -> list[Stage]:
    t0 = time.perf_counter()
    out: dict[str, str] = {}  # filled step by step, so it also says how far a failed run came
    failed, text = None, ""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        try:
            asyncio.run(_order(Path(tmp), out))
        except CheckError as e:
            failed, text = str(e).split("|", 1)
        except Exception as e:
            failed = next((sid for sid, _ in PIPELINE if sid not in out), "stop")
            text = f"stopped with {type(e).__name__}: {e}"[:200]
    ms = int((time.perf_counter() - t0) * 1000)
    stages = []
    for sid, name in PIPELINE:
        if sid == failed:
            stages.append(Stage(sid, name, "fail", text))
        elif sid in out:
            stages.append(Stage(sid, name, "pass", out[sid]))
        else:
            stages.append(Stage(sid, name, "fail", "not reached: an earlier step failed"))
    stages[0].ms = ms  # one run covers all four
    return stages


def _clock() -> str:
    ny = ZoneInfo("America/New_York")
    winter, summer = (datetime(2026, mth, 1, 12, tzinfo=UTC).astimezone(ny).hour for mth in (1, 7))
    if (winter, summer) != (7, 8):
        raise CheckError("the time-zone data is wrong, so market hours and news times would be too")
    now = datetime.now(UTC)
    if now.year < 2026:
        raise CheckError(f"this PC's clock says {now:%d %B %Y}. Set the date and time in Windows")
    if abs(now.timestamp() - time.time()) > 2:
        raise CheckError("this PC's clock jumps")
    return f"{now:%d %b %Y %H:%M} UTC; summer and winter time are handled"


def _run(sid: str, name: str, fn: Callable[[], str]) -> Stage:
    t0 = time.perf_counter()
    try:
        status, detail = "pass", fn()
    except CheckError as e:
        status, detail = "fail", str(e)
    except Exception as e:
        status, detail = "fail", f"stopped with {type(e).__name__}: {e}"[:200]
    return Stage(sid, name, status, detail, int((time.perf_counter() - t0) * 1000))


def run() -> Report:
    """The offline part (a few seconds). Blocking: call it from a thread when an event loop is running."""
    return Report([_run("data", "Market data", _data), _run("strategy", "Strategy and simulator", _strategy),
                   *_pipeline(), _run("clock", "Clock and time zones", _clock)])  # fmt: skip


async def connection_stage(live: Any, source: dict[str, Any]) -> Stage:
    """Does the connected platform answer? Practice mode has nothing to ask, which is fine."""
    name = "Price connection"
    if source.get("error"):
        return Stage("connection", name, "warn", str(source["error"]))
    if live is None:
        return Stage("connection", name, "pass", "practice prices; no platform is connected")
    t0 = time.perf_counter()
    try:
        await asyncio.wait_for(live.account(), 10)
    except Exception:
        return Stage("connection", name, "fail", "the trading platform does not answer")
    ms = int((time.perf_counter() - t0) * 1000)
    return Stage("connection", name, "pass", f"the trading platform answered in {ms} ms", ms)


def calendar_stage(calendar: Any) -> Stage:
    name = "News calendar"
    age = calendar.age() if calendar is not None else None
    if age is None:
        return Stage("calendar", name, "warn", "no calendar loaded, so the bot cannot pause around big news")
    if age > CALENDAR_STALE:
        return Stage("calendar", name, "warn", f"last updated {age.days} days ago: news pauses may be missed")
    return Stage("calendar", name, "pass", "up to date")


async def run_all(live: Any, source: dict[str, Any], calendar: Any) -> Report:
    report = await asyncio.to_thread(run)
    report.stages += [await connection_stage(live, source), calendar_stage(calendar)]
    return report
