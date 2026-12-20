"""Price-action strategies: candle at S/R (S9), pullback continuation (S10), breakout-retest (S11). Experimental."""

from __future__ import annotations

from typing import Any

from app.strategies.base import Param, Rationale, Signal, Strategy
from app.strategies.context import StrategyContext


def _trend_side(ctx: StrategyContext) -> tuple[int, str]:
    """Bigger-timeframe trend when higher bars are loaded, else this chart's price vs EMA200."""
    b = ctx.htf_bias()
    if b:
        return b, f"The bigger timeframe is in an {'up' if b > 0 else 'down'}trend"
    e = float(ctx.ind("ema", 200)[-1])
    if e != e:
        return 0, ""
    side = 1 if ctx.close > e else -1
    return side, f"Price is {'above' if side > 0 else 'below'} the 200 EMA ({ctx.f.timeframe})"


class CandleAtLevel(Strategy):
    """S9: pin bar or engulfing candle at a well-tested support/resistance zone, with the trend."""

    id = "s9_price_action_sr"
    name = "Candle signal at support/resistance"
    description = ("Buys a pin bar or engulfing candle that forms at a support tested at least 3 times, when the "
                   "bigger trend is up (mirror at resistance). Stop beyond the candle's wick, target 2R.")  # fmt: skip
    evidence_grade = "experimental"
    family = "price_action"
    timeframes = frozenset({"M15", "M30", "H1", "H4", "D1"})
    suitable_regimes = frozenset({"trend", "range", "unclear"})  # the trend filter is inside the rule
    expectation = "Candles alone showed no edge in our study (docs/studies/pattern-stats.md); here they are a trigger at a level, which T14 must still prove."
    params = (
        Param("min_touches", 3, 2, 6, help="The zone must have turned price this many times"),
        Param("target_r", 2.0, 1.0, 4.0),
    )

    def warmup(self) -> int:
        return 210

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        if ctx.trade is not None:
            return []
        cands = [d for d in ctx.detections("engulfing", "pin_bar", within=0)]
        if not cands:
            return []
        d = cands[-1]
        side = d.direction
        lo, hi = float(ctx.l[-1]), float(ctx.h[-1])
        want = "support" if side > 0 else "resistance"
        zones = [z for z in ctx.zones() if z.kind == want and z.touches >= self.p["min_touches"]
                 and (z.bottom <= lo <= z.top + 0.2 * ctx.atr if side > 0 else z.bottom - 0.2 * ctx.atr <= hi <= z.top)]  # fmt: skip
        if not zones:
            return []
        tside, ttxt = _trend_side(ctx)
        if tside != side:
            return []
        why = Rationale()
        why.note(ttxt)
        why.note(zones[0].text)
        why.note(d.text)
        stop = lo - 0.1 * ctx.atr if side > 0 else hi + 0.1 * ctx.atr
        target = ctx.close + side * self.p["target_r"] * abs(ctx.close - stop)
        return [self.entry(ctx, side, stop=stop, targets=[target], why=why, confidence=0.45,
                           exit_plan=f"Stop beyond the wick; target {self.p['target_r']:g}R.")]  # fmt: skip


class PullbackContinuation(Strategy):
    """S10: in a trend, wait for a pullback into 38.2-61.8% (or S/R), then a close beyond the previous candle."""

    id = "s10_pullback_continuation"
    name = "Pullback continuation"
    description = ("In an uptrend, waits for price to pull back 38-62% of the last move (or to a support), then "
                   "for the first candle that closes above the previous candle's high. A buy-stop goes just above "
                   "that candle; stop below the pullback low; target the last run's highest close.")  # fmt: skip
    evidence_grade = "experimental"
    family = "trend"
    timeframes = frozenset({"H4", "D1"})
    suitable_regimes = frozenset({"trend", "unclear"})
    expectation = "A course setup (Graystone style). Few signals; unproven until T14."
    params = (
        Param("fib_low", 0.382, 0.2, 0.5),
        Param("fib_high", 0.618, 0.5, 0.8),
        Param("buffer_atr", 0.1, 0.0, 0.5, help="Entry and stop buffer"),
        Param("expires", 3, 1, 10, help="Cancel the stop order after this many bars"),
    )

    def warmup(self) -> int:
        return 120

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        if ctx.trade is not None:
            return []
        side = ctx.trend
        if not side or ctx.phase != -1:
            return []
        want = "swing_high" if side > 0 else "swing_low"
        sw = [s for s in ctx.f.analysis.swing_list if s.at <= ctx.t and s.kind == want]
        if not sw:
            return []
        ext = sw[-1]
        prot = float(ctx.f.analysis.protected[ctx.t])
        if prot != prot or (ext.price - prot) * side <= 0:
            return []
        span = abs(ext.price - prot)
        since = ctx.t - ext.start
        if since < 2:
            return []
        pb_ext = ctx.lowest(since) if side > 0 else ctx.highest(since)
        depth = abs(ext.price - pb_ext) / span
        why = Rationale()
        in_fib = self.p["fib_low"] <= depth <= self.p["fib_high"] + 0.1
        at_sr = any(z.bottom - 0.2 * ctx.atr <= pb_ext <= z.top + 0.2 * ctx.atr
                    for z in ctx.zones() if z.kind == ("support" if side > 0 else "resistance"))  # fmt: skip
        if not (in_fib or at_sr):
            return []
        why.note(f"{'Up' if side > 0 else 'Down'}trend by structure, now pulling back")
        why.note(
            f"The pullback reached {depth:.0%} of the last move"
            + (" at a support/resistance zone" if at_sr else "")
        )
        trig = ctx.c[-1] > ctx.h[-2] if side > 0 else ctx.c[-1] < ctx.l[-2]
        if not why.check(
            trig, f"This candle closed {'above the previous high' if side > 0 else 'below the previous low'}"
        ):
            return []
        buf = max(2 * ctx.pip, self.p["buffer_atr"] * ctx.atr)
        price = float(ctx.h[-1]) + buf if side > 0 else float(ctx.l[-1]) - buf
        stop = pb_ext - side * buf
        lo_i = ext.start - 60
        run_c = ctx.c[max(0, lo_i) : ext.start + 1]
        target = float(run_c.max() if side > 0 else run_c.min())
        if (target - price) * side <= 0:
            return []
        meta: dict[str, Any] = {"depth": round(depth, 3)}
        return [self.entry(ctx, side, stop=stop, targets=[target], why=why, confidence=0.45, price=price,
                           order_type="stop", expires=self.p["expires"],
                           exit_plan="Target the previous run's extreme close; stop beyond the pullback.", **meta)]  # fmt: skip


class BreakoutRetest(Strategy):
    """S11: after a triangle/wedge/rectangle/flag breakout, buy the retest of the broken line."""

    id = "s11_breakout_retest"
    name = "Breakout and retest"
    description = ("After price breaks out of a triangle, wedge, rectangle or flag, waits for it to come back and "
                   "test the broken line, then enters on the first candle that moves away again. Stop 1 ATR beyond "
                   "the retest, target 2R; the stop moves to break-even at 1R.")  # fmt: skip
    evidence_grade = "experimental"
    family = "breakout"
    timeframes = frozenset({"M15", "M30", "H1", "H4", "D1"})
    suitable_regimes = frozenset({"trend", "range", "unclear"})  # flags additionally need a (volatile) trend
    expectation = "Many breakouts never retest and some retests fail; unproven until T14."
    params = (
        Param("within", 15, 5, 40, help="The retest must come within this many bars of the breakout"),
        Param("tol_atr", 0.25, 0.1, 0.6, help="How close to the line counts as a retest"),
        Param("target_r", 2.0, 1.0, 4.0),
    )

    def warmup(self) -> int:
        return 120

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        if ctx.trade is not None:
            return []
        used: set[Any] = ctx.state.setdefault("used", set())
        pats = [d for d in ctx.detections("triangle", "wedge", "rectangle", "flag", within=self.p["within"])
                if d.at < ctx.t and (d.kind, d.at) not in used]  # fmt: skip
        if not pats:
            return []
        d = pats[-1]
        side = d.direction
        if d.kind == "flag" and not ctx.regime.volatile_trend(ctx.t) and ctx.regime.regime[ctx.t] != "trend":
            return []
        a = ctx.atr
        lvl = float(d.price)
        seg_l, seg_h = ctx.l[d.at + 1 :], ctx.h[d.at + 1 :]
        if side > 0:
            touched = float(seg_l.min()) <= lvl + self.p["tol_atr"] * a
            held = ctx.close > lvl and float(seg_l.min()) > lvl - a
            go = ctx.c[-1] > ctx.o[-1]
        else:
            touched = float(seg_h.max()) >= lvl - self.p["tol_atr"] * a
            held = ctx.close < lvl and float(seg_h.max()) < lvl + a
            go = ctx.c[-1] < ctx.o[-1]
        if not (touched and held and go):
            return []
        used.add((d.kind, d.at))
        why = Rationale()
        why.note(d.text)
        why.note(f"Price came back to test the broken line ({self.px(ctx, lvl)}) and held")
        why.note(f"This candle closed {'up' if side > 0 else 'down'}, away from the line")
        swing = float(seg_l.min()) if side > 0 else float(seg_h.max())
        stop = swing - side * a
        target = ctx.close + side * self.p["target_r"] * abs(ctx.close - stop)
        return [self.entry(ctx, side, stop=stop, targets=[target], why=why, confidence=0.45,
                           exit_plan=f"Target {self.p['target_r']:g}R; move the stop to break-even at 1R.")]  # fmt: skip
