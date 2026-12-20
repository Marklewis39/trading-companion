"""Trading Plan builder backend (T12): a user's plan in four sections compiled into a Strategy.

A plan is plain data, so the no-code screen (T23) only has to edit a dict:

    {"name": "My dip buyer", "side": "buy",
     "entry": [{"if": "close_above_ema", "n": 200}, {"if": "rsi_below", "n": 2, "level": 10}],
     "exit": {"mode": "fixed_R", "r": 2},
     "stop": {"mode": "atr", "mult": 1.5},
     "management": "breakeven_at_1R",
     "risk": {"risk_pct": 0.5, "max_trades_per_day": 2}}

Every user plan starts as ``draft``/``paper`` and must pass T14 before it can leave paper mode.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from app.strategies.base import Param, Rationale, Signal, Strategy
from app.strategies.context import StrategyContext

Cond = Callable[[StrategyContext, dict[str, Any]], tuple[bool, str]]


def _close_above_ema(ctx: StrategyContext, a: dict[str, Any]) -> tuple[bool, str]:
    e = float(ctx.ind("ema", int(a.get("n", 200)))[-1])
    return (
        ctx.close > e,
        f"Price closed above the {a.get('n', 200)} EMA ({ctx.f.digits and round(e, ctx.f.digits)})",
    )


def _close_below_ema(ctx: StrategyContext, a: dict[str, Any]) -> tuple[bool, str]:
    e = float(ctx.ind("ema", int(a.get("n", 200)))[-1])
    return ctx.close < e, f"Price closed below the {a.get('n', 200)} EMA ({round(e, ctx.f.digits)})"


def _ema_cross(up: bool) -> Cond:
    def f(ctx: StrategyContext, a: dict[str, Any]) -> tuple[bool, str]:
        fa, sl = ctx.ind("ema", int(a.get("fast", 20))), ctx.ind("ema", int(a.get("slow", 50)))
        if len(fa) < 2:
            return False, ""
        hit = (fa[-2] <= sl[-2] and fa[-1] > sl[-1]) if up else (fa[-2] >= sl[-2] and fa[-1] < sl[-1])
        return bool(
            hit
        ), f"The {a.get('fast', 20)} EMA crossed {'above' if up else 'below'} the {a.get('slow', 50)} EMA"

    return f


def _rsi(below: bool) -> Cond:
    def f(ctx: StrategyContext, a: dict[str, Any]) -> tuple[bool, str]:
        r = float(ctx.ind("rsi", int(a.get("n", 14)))[-1])
        lvl = float(a.get("level", 30 if below else 70))
        ok = math.isfinite(r) and (r < lvl if below else r > lvl)
        return ok, f"RSI({a.get('n', 14)}) is {r:.0f}, {'under' if below else 'over'} {lvl:g}"

    return f


def _breakout(high: bool) -> Cond:
    def f(ctx: StrategyContext, a: dict[str, Any]) -> tuple[bool, str]:
        n = int(a.get("n", 20))
        lvl = ctx.highest(n, skip=1) if high else ctx.lowest(n, skip=1)
        return (ctx.close > lvl) if high else (
            ctx.close < lvl
        ), f"Price closed beyond the {n}-bar {'high' if high else 'low'}"

    return f


def _candle(ctx: StrategyContext, a: dict[str, Any]) -> tuple[bool, str]:
    kinds = a.get("kinds", ("engulfing", "pin_bar"))
    want = a.get("direction", 0)
    ds = [d for d in ctx.detections(*kinds, within=0) if not want or d.direction == want]
    return bool(ds), ds[-1].text if ds else ""


def _at_zone(kind: str) -> Cond:
    def f(ctx: StrategyContext, a: dict[str, Any]) -> tuple[bool, str]:
        lo, hi = float(ctx.l[-1]), float(ctx.h[-1])
        for z in ctx.zones():
            if (
                z.kind == kind
                and z.touches >= int(a.get("min_touches", 2))
                and z.bottom <= (lo if kind == "support" else hi) <= z.top
            ):
                return True, z.text
        return False, ""

    return f


def _regime(ctx: StrategyContext, a: dict[str, Any]) -> tuple[bool, str]:
    want = set(a.get("labels", ("trend_up",)))
    lab = ctx.regime_label
    return lab in want or ctx.regime.regime[ctx.t] in want, f"The market is {lab.replace('_', ' ')}"


def _session(ctx: StrategyContext, a: dict[str, Any]) -> tuple[bool, str]:
    lo, hi = a.get("utc_hours", (7, 16))
    return lo <= ctx.time.hour < hi, f"Inside trading hours ({lo}:00-{hi}:00 UTC)"


def _htf(ctx: StrategyContext, a: dict[str, Any]) -> tuple[bool, str]:
    b = ctx.htf_bias()
    want = int(a.get("direction", 1))
    return b == want, f"The bigger timeframe points {'up' if want > 0 else 'down'}"


CONDITIONS: dict[str, Cond] = {
    "close_above_ema": _close_above_ema, "close_below_ema": _close_below_ema,
    "ema_cross_up": _ema_cross(True), "ema_cross_down": _ema_cross(False),
    "rsi_below": _rsi(True), "rsi_above": _rsi(False),
    "breakout_high": _breakout(True), "breakout_low": _breakout(False),
    "candle": _candle, "at_support": _at_zone("support"), "at_resistance": _at_zone("resistance"),
    "regime": _regime, "session": _session, "htf_bias": _htf,
}  # fmt: skip
EXIT_MODES = ("fixed_R", "atr_multiple", "structure_target", "ma20_trail", "chandelier")
MANAGEMENT = ("set_and_forget", "breakeven_at_1R", "partials")


class RuleStrategy(Strategy):
    """A user's plan. Built by ``compile_plan``; the class attributes are set per instance."""

    id = "user_plan"
    name = "My plan"
    description = "A trading plan you wrote in the plan builder."
    family = "user"
    evidence_grade = "experimental"
    params = (Param("plan", None),)

    def __init__(self, plan: dict[str, Any]) -> None:
        super().__init__(plan=plan)
        self.plan = plan
        self.id = "user:" + str(plan.get("id") or plan["name"]).lower().replace(" ", "_")  # type: ignore[misc]
        self.name = plan["name"]  # type: ignore[misc]

    def warmup(self) -> int:
        return 210

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        pl = self.plan
        side = 1 if pl.get("side", "buy") == "buy" else -1
        ex = pl.get("exit", {"mode": "fixed_R", "r": 2})
        if ctx.trade is not None:
            if ex.get("mode") in ("ma20_trail", "chandelier") and ctx.trade.filled:
                why = Rationale()
                if ex["mode"] == "ma20_trail":
                    m = float(ctx.ind("sma", 20)[-1])
                    if (ctx.close - m) * side < 0:
                        why.note("Price closed back through the 20-bar average")
                        return [self.exit(ctx, why)]
                else:
                    since = ctx.t - ctx.trade.opened_at + 1
                    lvl = (
                        (ctx.highest(since) - 3 * ctx.atr) if side > 0 else (ctx.lowest(since) + 3 * ctx.atr)
                    )
                    if (ctx.close - lvl) * side < 0:
                        why.note("Price closed through the chandelier trailing stop")
                        return [self.exit(ctx, why)]
            return []
        risk = pl.get("risk", {})
        day = ctx.time.date()
        st = ctx.state
        if st.get("day") != day:
            st["day"], st["count"] = day, 0
        if st["count"] >= int(risk.get("max_trades_per_day", 99)):
            return []
        why = Rationale()
        for c in pl.get("entry", []):
            ok, text = CONDITIONS[c["if"]](ctx, c)
            if not why.check(ok, text):
                return []
        sp = pl.get("stop", {"mode": "atr", "mult": 1.5})
        a = ctx.atr
        if sp.get("mode") == "swing":
            stop = ctx.lowest(10) - 0.1 * a if side > 0 else ctx.highest(10) + 0.1 * a
        else:
            stop = ctx.close - side * float(sp.get("mult", 1.5)) * a
        r = abs(ctx.close - stop)
        mode = ex.get("mode", "fixed_R")
        targets: list[float] = []
        if mode == "fixed_R":
            targets = [ctx.close + side * float(ex.get("r", 2)) * r]
        elif mode == "atr_multiple":
            targets = [ctx.close + side * float(ex.get("mult", 3)) * a]
        elif mode == "structure_target":
            want = "swing_high" if side > 0 else "swing_low"
            sw = [s.price for s in ctx.f.analysis.swing_list if s.at <= ctx.t and s.kind == want
                  and (s.price - ctx.close) * side > 0]  # fmt: skip
            targets = [sw[-1]] if sw else [ctx.close + side * 2 * r]
        st["count"] += 1
        mg = pl.get("management", "set_and_forget")
        return [self.entry(ctx, side, stop=stop, targets=targets, why=why, confidence=0.4,
                           exit_plan=f"Exit: {mode.replace('_', ' ')}; management: {mg.replace('_', ' ')}.")]  # fmt: skip


def compile_plan(plan: dict[str, Any]) -> RuleStrategy:
    """Check a plan and turn it into a strategy. Raises ValueError with a plain message on a bad plan."""
    if not plan.get("name"):
        raise ValueError("Give the plan a name")
    if plan.get("side", "buy") not in ("buy", "sell"):
        raise ValueError("Side must be buy or sell")
    entry = plan.get("entry") or []
    if not entry:
        raise ValueError("Entry criteria: add at least one condition")
    for c in entry:
        if c.get("if") not in CONDITIONS:
            raise ValueError(f"Unknown entry condition {c.get('if')!r}; choose from {', '.join(CONDITIONS)}")
    if plan.get("exit", {}).get("mode", "fixed_R") not in EXIT_MODES:
        raise ValueError(f"Exit rule must be one of {', '.join(EXIT_MODES)}")
    if plan.get("management", "set_and_forget") not in MANAGEMENT:
        raise ValueError(f"Trade management must be one of {', '.join(MANAGEMENT)}")
    rp = float(plan.get("risk", {}).get("risk_pct", 1.0))
    if not 0 < rp <= 2:
        raise ValueError("Risk per trade must be above 0% and at most 2%")
    return RuleStrategy(plan)


TEMPLATES: list[dict[str, Any]] = [
    {"name": "Trend dip buyer", "side": "buy",
     "entry": [{"if": "close_above_ema", "n": 200}, {"if": "rsi_below", "n": 2, "level": 10}],
     "exit": {"mode": "fixed_R", "r": 2}, "stop": {"mode": "atr", "mult": 2}, "management": "set_and_forget",
     "risk": {"risk_pct": 0.5, "max_trades_per_day": 1}},
    {"name": "Breakout with trend", "side": "buy",
     "entry": [{"if": "breakout_high", "n": 20}, {"if": "regime", "labels": ["trend_up"]}],
     "exit": {"mode": "chandelier"}, "stop": {"mode": "atr", "mult": 2}, "management": "breakeven_at_1R",
     "risk": {"risk_pct": 0.5, "max_trades_per_day": 1}},
    {"name": "Candle at support", "side": "buy",
     "entry": [{"if": "at_support", "min_touches": 3}, {"if": "candle", "direction": 1},
               {"if": "close_above_ema", "n": 200}],
     "exit": {"mode": "fixed_R", "r": 2}, "stop": {"mode": "swing"}, "management": "breakeven_at_1R",
     "risk": {"risk_pct": 0.5, "max_trades_per_day": 2}},
]  # fmt: skip
