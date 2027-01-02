"""The text panel the MT5 ``CompanionOverlay`` indicator shows on whatever chart the user has open.

The indicator asks: every few seconds it writes ``ask_<login>_<symbol>_<timeframe>.txt`` (content ``symbol|M15``) into
``<Common\\Files>\\companion``. The core answers with ``panel_<same>.txt``: the first line is the time (epoch seconds, so
the indicator can tell when the app is closed), every other line is ``tone|text``, already wrapped for the chart.

Its buttons write ``do_<login>_<symbol>_<timeframe>.txt``: ``auto|buy|sell|place|close``, the plan's id, the capital and the
profit wanted. The indicator itself cannot trade: a plan and its order go through the app's planner, risk rules and
permission mode. Any program of this Windows user could write such a file, so orders from here never reach a
real-money account.

Reading a chart costs seconds of processor time, so it never happens around a quarter-hour candle close, when the
strategies act. Test results are the saved ones: no simulation is started from here.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import textwrap
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.bridges.overlay import file_name, overlay_dir
from app.domain import Direction, Timeframe, TradePlanRequest
from app.domain.symbols import canonical_symbol
from app.execution import OrderState
from app.strategies import REGISTRY

if TYPE_CHECKING:
    from app.api.glue import PlanService
    from app.autopilot import Autopilot

log = logging.getLogger(__name__)

WIDTH = 58  # MT5 cuts a chart label at 63 characters
ASK_FRESH = 30.0  # seconds: the indicator asks every 5
QUIET = (20, 840)  # seconds after a quarter hour between which a chart may be read
DO_FRESH = 10.0  # seconds: an older button press is dropped, not acted on late
MIN_TRADES = 30  # fewer test trades than this say nothing
TIMEFRAMES = (
    Timeframe.M1,
    Timeframe.M5,
    Timeframe.M15,
    Timeframe.M30,
    Timeframe.H1,
    Timeframe.H4,
    Timeframe.D1,
)

LIMITS = {  # the time limit a plan made on this chart gets, so that the planner reads similar candles
    Timeframe.M1: timedelta(hours=2),
    Timeframe.M5: timedelta(hours=2),
    Timeframe.M15: timedelta(hours=8),
    Timeframe.M30: timedelta(hours=8),
    Timeframe.H1: timedelta(days=2),
    Timeframe.H4: timedelta(days=20),
    Timeframe.D1: timedelta(days=20),
}

# tone (h heading, n normal, g good, w warning, m muted; p = the id of the plan shown, "-" if it can't be placed), text
Line = tuple[str, str]


@dataclass(frozen=True)
class Test:
    strategy: str
    symbol: str  # canonical
    timeframe: str
    trades: int
    won: float
    each: float  # average result per trade in R, after costs

    @property
    def good(self) -> bool:
        return self.trades >= MIN_TRADES and self.each > 0

    def text(self) -> str:
        return f"{self.trades} trades, {self.won:.0%} won, {self.each:+.2f}R each after costs"


def saved_tests(folder: Path) -> list[Test]:
    """The newest saved backtest per strategy, market and timeframe (single-market tests only)."""
    out: dict[tuple[str, str, str], Test] = {}
    for f in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            (strategy,), (symbol,), m = d["strategies"], d["symbols"], d["metrics"]
            t = Test(strategy["id"], canonical_symbol(symbol), d["timeframe"], int(m["trades"]),
                     float(m["win_rate"] or 0), float(m["expectancy_r"] or 0))  # fmt: skip
        except (OSError, ValueError, KeyError, TypeError):
            continue
        out[(t.strategy, t.symbol, t.timeframe)] = t
    return list(out.values())


def suits(strategy: str, labels: list[str] | None) -> bool:
    """Is the strategy made for this kind of market? Unknown (a timeframe that was not read) counts as yes."""
    fit = REGISTRY[strategy].suitable_regimes
    return not fit or labels is None or bool(fit & set(labels))


def lines(symbol: str, tf: str, read: dict[str, Any], tests: list[Test], jobs: list[dict[str, Any]], mode: str, news: str | None,
          read_at: datetime) -> list[Line]:  # fmt: skip
    st = read["strategies"]
    out: list[Line] = [("h", "MARKET NOW"), ("n", read["market"]), ("h", "THIS CHART")]
    out += [("n", x) for x in read["chart"][:4]] or [("n", "Nothing special on this chart.")]

    out.append(("h", "TRADE IDEA"))
    if st["verdict"] == "trade":
        out.append(("w", f"{st['reason']} Not a proven signal: see the test results."))
    else:
        out.append(("n", f"No good trade now. {st['reason']}"))

    out.append(("h", "STRATEGIES FOR THIS MARKET"))
    here = [
        t
        for t in tests
        if t.symbol == canonical_symbol(symbol) and suits(t.strategy, read["regimes"].get(t.timeframe))
    ]
    here.sort(key=lambda t: (-t.good, -t.each))
    if not any(t.good for t in here):
        out.append(("w", "None that fits this market has a good test result."))
    for i, t in enumerate(here[:3]):
        tag = "Best tested: " if i == 0 and t.good else ""
        out.append(("g" if t.good else "m", f"{tag}{REGISTRY[t.strategy].name} ({t.timeframe}): {t.text()}"))

    out.append(("h", f"THE BOT ON THIS MARKET ({mode} mode)"))
    mine = [j for j in jobs if canonical_symbol(j["symbol"]) == canonical_symbol(symbol)]
    out += [("n", f"{j['name']} ({j['timeframe']}): {j['last']}") for j in mine] or [
        ("m", "No strategy is switched on for this market.")
    ]
    if news:
        out += [("h", "NEWS"), ("n", news)]
    out.append(
        (
            "m",
            f"{tf} chart read at {read_at.astimezone():%H:%M} your time. Tests show the past, not the future.",
        )
    )
    return out


def plan_lines(p: dict[str, Any], limit: timedelta, where: str) -> list[Line]:
    """One trade plan for the panel: what was picked and why, the levels, the money and the odds."""
    picked = (p["strategies"] or {}).get("picked")
    hours = limit.total_seconds() / 3600
    span = f"{hours:g} hours" if hours < 24 else f"{hours / 24:g} days"
    out: list[Line] = [("h", f"TRADE PLAN ({p['timeframe']} candles, up to {span})")]
    if p["side"] is None:
        return [*out, ("w", "NO TRADE"), ("n", p["direction_reason"])]
    out.append(("n", f"{p['side'].upper()} {p['lots']} lots at {p['entry']}"))
    if picked:
        out += [("h", f"STRATEGY: {picked['name']}"), *(("n", w) for w in picked["why"][:3])]
        out.append(("g" if picked["proven"] else "w", picked["test"]))
    else:
        out.append(("m", p["direction_reason"]))
    if p["verdict"] != "blocked":
        cash = p["currency"]
        out.append(("n", f"Stop {p['stop']}: lose about {float(p['risk_money']):.2f} {cash}"))
        gain = float(p["reward_money"]) - float(p["costs"])
        out.append(("n", f"Target {p['target']}: make about {gain:.2f} {cash} after costs"))
    if p["sim"]:
        out.append(
            (
                "n",
                f"Odds: target first {p['sim']['p_target']:.0%}, needs {p['sim']['breakeven']:.0%} to break even",
            )
        )
    out.append(("g" if p["verdict"] == "go" else "w", f"Verdict: {p['verdict'].upper()}"))
    out += [("n", r) for r in p["reasons"][:3]] + [("m", w) for w in p["warnings"][:3]]
    return [*out, ("m", f"Goes to: {where}. A plan is good for 2 minutes.")]


def wrap(rows: list[Line]) -> str:
    """One ``tone|text`` line per chart label; a continued line keeps its tone."""
    return "\n".join(
        f"{tone}|{part}" for tone, text in rows for part in textwrap.wrap(" ".join(text.split()), WIDTH)
    )


@dataclass
class Shown:
    """The plan a chart shows instead of its explanation, until the user closes it."""

    rows: list[Line]
    plan: dict[str, Any] | None = None  # set while it can be placed


@dataclass
class ChartPanel:
    plans: PlanService
    autopilot: Autopilot
    login: str
    folder: Path = field(default_factory=overlay_dir)
    wall: Callable[[], float] = time.time
    _read: dict[str, tuple[int, datetime, dict[str, Any]]] = field(default_factory=dict)
    _tests: tuple[float, list[Test]] = (-1.0, [])
    _shown: dict[str, Shown] = field(default_factory=dict)

    def asked(self) -> list[tuple[str, str, str]]:
        """(key, symbol, timeframe) of every chart that shows the panel now; files of closed charts are removed."""
        out = []
        for f in sorted(self.folder.glob(f"ask_{file_name(self.login, '')[:-5]}*.txt")):
            key = f.stem.removeprefix("ask_")
            try:
                if self.wall() - f.stat().st_mtime > ASK_FRESH:
                    f.unlink(missing_ok=True)
                    (self.folder / f"panel_{key}.txt").unlink(missing_ok=True)
                    (self.folder / f"do_{key}.txt").unlink(missing_ok=True)
                    self._read.pop(key, None)
                    self._shown.pop(key, None)
                    continue
                symbol, _, tf = f.read_text(encoding="utf-8").strip().partition("|")
            except (OSError, ValueError):
                continue  # being written right now
            if symbol and tf:
                out.append((key, symbol, tf))
        return out

    def tests(self) -> list[Test]:
        folder = self.plans.engine.data_dir / "backtests"
        stamp = folder.stat().st_mtime if folder.exists() else 0.0
        if stamp != self._tests[0]:
            self._tests = (stamp, saved_tests(folder))
        return self._tests[1]

    def _news(self, symbol: str) -> str | None:
        if why := self.plans.news_block(symbol):
            return why
        e = self.plans.next_event(symbol, high_only=True)
        return (
            f"Next big one: {e.currency} {e.title}, {e.time_utc.astimezone():%a %d %b %H:%M} your time."
            if e
            else None
        )

    async def step(self) -> None:
        for key, symbol, name in self.asked():
            self._write(key, await self._rows(key, symbol, name))

    # ---- buttons

    def _pressed(self, key: str) -> list[str] | None:
        """The button press waiting for this chart, at most once. The rename fails while MT5 still writes the file."""
        mine = self.folder / f"do_{key}.tmp"
        try:
            os.replace(self.folder / f"do_{key}.txt", mine)
            age = self.wall() - mine.stat().st_mtime
            parts = mine.read_text(encoding="utf-8").strip().split("|")
        except (OSError, ValueError):
            return None
        return parts if len(parts) == 4 and age <= DO_FRESH else None

    async def act(self) -> bool:
        """Do what the buttons ask. True when a chart has something new to show."""
        done = False
        for key, symbol, name in self.asked():
            if name not in {t.value for t in TIMEFRAMES} or (press := self._pressed(key)) is None:
                continue
            what, plan_id, capital, profit = press
            if what == "close":
                self._shown.pop(key, None)
            elif what == "place":
                self._shown[key] = await self._place(self._shown.get(key), plan_id)
            elif what in {d.value for d in Direction}:
                self._write(key, [("m", "Checking the market and making a plan. This can take a minute.")])
                self._shown[key] = await self._plan(symbol, Timeframe(name), Direction(what), capital, profit)
            done = True
        return done

    async def _plan(self, symbol: str, tf: Timeframe, way: Direction, capital: str, profit: str) -> Shown:
        into = self.plans.clock().timestamp() % 900
        if not QUIET[0] <= into <= QUIET[1]:
            wait = int((QUIET[0] - into) % 900) + 1
            return Shown(
                [("w", f"The bot's own strategies check the market now. Try again in {wait} seconds.")]
            )
        try:
            money, want = Decimal(capital), Decimal(profit)
        except InvalidOperation:
            money = want = Decimal(0)
        if not (money.is_finite() and want.is_finite() and money > 0 and want > 0):
            return Shown(
                [("w", "Capital and profit must be more than 0: see the indicator's settings (Ctrl+I).")]
            )
        req = TradePlanRequest(symbol=symbol, capital=money, target_profit=want, time_limit=LIMITS[tf], direction=way)  # fmt: skip
        try:
            p = await self.plans.plan(req)
        except Exception as e:
            log.warning("panel plan: %s", type(e).__name__)
            return Shown([("w", f"No plan could be made: {e}")])
        paper = p["venue"] == "paper"
        allowed = paper or self._demo()
        where = "practice trades in the app" if paper else "your broker's demo account"
        rows = plan_lines(
            p, LIMITS[tf], where if allowed else "nowhere. Real money is only traded from the app"
        )
        return Shown(rows, p if allowed and p["side"] and p["verdict"] != "blocked" else None)

    def _demo(self) -> bool:
        return getattr(self.plans.engine.live, "is_demo", False) is True

    async def _place(self, shown: Shown | None, plan_id: str) -> Shown:
        from app.api.glue import PlanError

        if shown is None:
            return Shown([("w", "That plan is gone. Nothing was sent: make a new one.")])
        if shown.plan is None or shown.plan["id"] != plan_id:
            return shown  # pressed again after the answer: keep the answer on the chart
        plan, shown.plan = shown.plan, None  # one order per plan, whatever happens next
        paper = plan["venue"] == "paper"
        if not paper and not self._demo():
            return Shown([("w", "This is not a demo account. Nothing was sent: use the app.")])
        try:
            o = await self.plans.send(plan_id, paper=paper, confirmed=True)
        except PlanError as e:
            return Shown([("w", f"Nothing was sent: {e}")])
        except Exception as e:
            log.warning("panel order: %s", type(e).__name__)
            return Shown(
                [
                    (
                        "w",
                        "The answer did not arrive, so the trade may be open. Check MT5's Trade tab before you try again.",
                    )
                ]
            )
        if o.state is OrderState.FILLED:
            kind = "practice" if o.paper else "demo"
            return Shown([("g", f"Trade opened ({kind}): {plan['side'].upper()} {plan['lots']} lots {plan['symbol']}."),
                          ("n", f"Stop {plan['stop']}, target {plan['target']}.")])  # fmt: skip
        if o.state is OrderState.SUGGESTED:
            return Shown(
                [("w", "Suggest mode is on: nothing was sent. Change the mode in the app to trade.")]
            )
        return Shown([("w", f"Order {o.state.value.replace('_', ' ')}. {'; '.join(o.reasons)}")])

    async def _rows(self, key: str, symbol: str, name: str) -> list[Line]:
        if shown := self._shown.get(key):
            p = shown.plan
            if p is not None and self.plans.clock() >= datetime.fromisoformat(p["expires_at"]):
                shown.plan = p = None
                shown.rows.append(("w", "This plan is more than 2 minutes old: make a new one."))
            return [*shown.rows, ("p", p["id"] if p else "-")]
        if name not in {t.value for t in TIMEFRAMES}:
            return [("w", f"The bot does not read {name} charts. Use M1, M5, M15, M30, H1, H4 or D1.")]
        tf = Timeframe(name)
        now = self.plans.clock()
        candle = int(now.timestamp() - QUIET[0]) // max(tf.seconds, Timeframe.M5.seconds)
        hit = self._read.get(key)
        if (hit is None or hit[0] != candle) and QUIET[0] <= now.timestamp() % 900 <= QUIET[1]:
            try:
                got = await self.plans.analysis(symbol, tf)
            except (
                Exception
            ) as e:  # kept until the next candle, so a chart that fails is not read again and again
                log.warning("panel %s: %s", key.partition("_")[2], type(e).__name__)
                got = {"error": str(e)}
            hit = self._read[key] = (candle, now, got)
        if hit is None:
            return [("m", "Reading this chart. This can take a minute.")]
        if "error" in hit[2]:
            return [("w", f"This chart cannot be read: {hit[2]['error']}")]
        broker = str(hit[2]["symbol"])
        bot = self.autopilot.view()
        return lines(
            broker,
            name,
            hit[2],
            self.tests(),
            bot["running"],
            bot["demo"]["mode"],
            self._news(broker),
            hit[1],
        )

    def _write(self, key: str, rows: list[Line]) -> None:
        target = self.folder / f"panel_{key}.txt"
        tmp = target.with_suffix(".tmp")
        tmp.write_text(f"{int(self.wall())}\n{wrap(rows)}\n", encoding="utf-8", newline="\n")
        os.replace(tmp, target)

    async def run(self, interval: float = 1.0) -> None:
        n = 0
        while True:
            try:
                if await self.act() or n % 3 == 0:
                    await self.step()
                n += 1
            except OSError as e:  # MT5 holds the file for a moment, or the folder is gone: next time
                log.info("panel: %s", type(e).__name__)
            await asyncio.sleep(interval)
