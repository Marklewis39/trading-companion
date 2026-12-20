"""Mean-reversion strategies: Connors RSI(2) (S4) and Bollinger reversion in ranges (S5)."""

from __future__ import annotations

import math

from app.strategies.base import Param, Rationale, Signal, Strategy
from app.strategies.context import StrategyContext


class ConnorsRsi2(Strategy):
    """S4: buy short, sharp dips in a long-term uptrend; sell the bounce."""

    id = "s4_connors_rsi2"
    name = "Connors RSI(2) dip buying"
    description = ("For indices and big stocks in a long-term uptrend (above the 200-day average): buys when the "
                   "2-day RSI drops under 10, sells when price closes above the 5-day average. A 3 ATR protective "
                   "stop is added (the original has none).")  # fmt: skip
    evidence_grade = "moderate"
    family = "reversion"
    asset_classes = frozenset({"index", "stock"})
    timeframes = frozenset({"D1"})
    suitable_regimes = frozenset({"range", "trend_up", "unclear"})
    expectation = ("Wins often (60-70%) with small gains; the rare big loss comes in crashes. Has weakened since it "
                   "became widely known.")  # fmt: skip
    params = (
        Param("rsi_below", 10.0, 2.0, 25.0, help="Buy when RSI(2) is below this"),
        Param("stop_atr", 3.0, 1.5, 5.0, help="Protective stop in ATR"),
        Param("allow_short", False, help="Mirror rule for shorts (not in the original)"),
    )

    def warmup(self) -> int:
        return 205

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        c = ctx.close
        sma5 = float(ctx.ind("sma", 5)[-1])
        why = Rationale()
        if ctx.trade is not None:
            if ctx.trade.side > 0 and c > sma5:
                why.note(f"Price closed above the 5-bar average ({self.px(ctx, sma5)}): the bounce is done")
                return [self.exit(ctx, why)]
            if ctx.trade.side < 0 and c < sma5:
                why.note(f"Price closed below the 5-bar average ({self.px(ctx, sma5)})")
                return [self.exit(ctx, why)]
            return []
        sma200 = float(ctx.ind("sma", 200)[-1])
        rsi2 = float(ctx.ind("rsi", 2)[-1])
        if not (math.isfinite(sma200) and math.isfinite(rsi2)):
            return []
        lvl = self.p["rsi_below"]
        if why.check(c > sma200, f"Long-term uptrend: price is above the 200-bar average ({self.px(ctx, sma200)})") \
                and why.check(rsi2 < lvl, f"Short-term dip: RSI(2) is {rsi2:.0f}, under {lvl:g}"):  # fmt: skip
            side = 1
        elif self.p["allow_short"] and c < sma200 and rsi2 > 100 - lvl:
            why = Rationale()
            why.note(f"Long-term downtrend and RSI(2) at {rsi2:.0f}, over {100 - lvl:g}")
            side = -1
        else:
            return []
        stop = c - side * self.p["stop_atr"] * ctx.atr
        conf = 0.5 + (0.1 if rsi2 < lvl / 2 or rsi2 > 100 - lvl / 2 else 0.0)
        return [self.entry(ctx, side, stop=stop, why=why, confidence=conf,
                           exit_plan="Exit on a close back beyond the 5-bar average, or at the stop.")]  # fmt: skip


class BollingerReversion(Strategy):
    """S5: in a range, buy a close back inside the lower band and aim for the middle band (mirror for shorts)."""

    id = "s5_bollinger_range"
    name = "Bollinger band reversion (ranges)"
    description = ("Only when the market is ranging: after a close outside the lower Bollinger band, buys the close "
                   "back inside and targets the middle band. Stop 1 ATR beyond the extreme.")  # fmt: skip
    evidence_grade = "experimental"
    family = "reversion"
    timeframes = frozenset({"M15", "M30", "H1", "H4", "D1"})
    suitable_regimes = frozenset({"range"})
    expectation = "Small, frequent targets; a range that turns into a trend produces a run of full stops."
    params = (
        Param("n", 20, 10, 50, help="Band length"),
        Param("mult", 2.0, 1.5, 3.0, help="Band width in standard deviations"),
        Param("stop_atr", 1.0, 0.5, 2.0, help="Stop beyond the extreme, in ATR"),
    )

    def warmup(self) -> int:
        return int(max(self.p["n"], 200)) + 5

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        if ctx.trade is not None:
            return []
        n, m = self.p["n"], self.p["mult"]
        lo = ctx.ind("bollinger", n, m, key="lower")
        hi = ctx.ind("bollinger", n, m, key="upper")
        mid = float(ctx.ind("bollinger", n, m, key="mid")[-1])
        c, pc = ctx.c[-1], ctx.c[-2]
        why = Rationale()
        why.note(f"The market is ranging ({ctx.regime_label})")
        a = ctx.atr
        if pc < lo[-2] and c > lo[-1] and c < mid:
            why.note("Price closed below the lower band and then back inside it")
            ext = min(ctx.l[-1], ctx.l[-2])
            stop = ext - self.p["stop_atr"] * a
            side = 1
        elif pc > hi[-2] and c < hi[-1] and c > mid:
            why.note("Price closed above the upper band and then back inside it")
            ext = max(ctx.h[-1], ctx.h[-2])
            stop = ext + self.p["stop_atr"] * a
            side = -1
        else:
            return []
        why.note(f"Target: the middle band ({self.px(ctx, mid)})")
        return [self.entry(ctx, side, stop=stop, targets=[mid], why=why, confidence=0.45,
                           exit_plan="Target the middle band; stop beyond the extreme.")]  # fmt: skip
