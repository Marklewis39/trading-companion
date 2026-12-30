"""Rules large trend-following funds and index hedgers leave behind in prices (S13, S14).

Only the parts a small account can copy are here. Market making, which earns banks and high-frequency firms most of
their trading income, needs client flow or microsecond execution and is deliberately not imitated.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from itertools import pairwise
from zoneinfo import ZoneInfo

import numpy as np

from app.strategies.base import ANY_REGIME, Param, Rationale, Signal, Strategy
from app.strategies.context import StrategyContext
from app.strategies.library.intraday import _hm
from app.strategies.library.trend import FX_GOLD_INDEX_CRYPTO


class MultiSpeedTrend(Strategy):
    """S13: fast, medium and slow moving-average crossovers, each measured in units of volatility, then averaged."""

    id = "s13_multispeed_trend"
    name = "Multi-speed trend"
    description = ("Compares a fast and a slow average at three speeds (about two weeks, one month and three months), "
                   "measures each gap against normal daily movement, and trades when the average is clearly up or "
                   "down.")  # fmt: skip
    evidence_grade = "strong"
    family = "trend"
    asset_classes = FX_GOLD_INDEX_CRYPTO
    timeframes = frozenset({"D1"})
    suitable_regimes = ANY_REGIME  # the blended trend score is its own filter
    expectation = ("Loses on more trades than it wins and can be down for a year or more. Funds run it on 50 to 100 "
                   "markets at once; on a handful of markets the ride is much rougher.")  # fmt: skip
    params = (
        Param("speeds", ((8, 24), (16, 48), (32, 96)), help="Fast and slow average spans in daily bars"),
        Param("enter", 0.5, 0.2, 1.5, help="Trend score needed to open a trade"),
        Param("leave", 0.0, 0.0, 0.4, help="Close when the score falls back to this level"),
        Param("stop_atr", 3.0, 1.5, 6.0, help="Protective stop in ATR(20); also sets the size"),
    )

    def warmup(self) -> int:
        return 3 * max(int(slow) for _, slow in self.p["speeds"])

    def scores(self, ctx: StrategyContext) -> list[float]:
        """Each speed's crossover in daily-volatility units, scaled for its horizon and capped at +/-2."""
        vol = float(np.std(np.diff(ctx.c[-61:])))
        if not math.isfinite(vol) or vol <= 0:
            return []
        out = []
        for fast, slow in self.p["speeds"]:
            gap = float(ctx.ind("ema", fast)[-1] - ctx.ind("ema", slow)[-1])
            if not math.isfinite(gap):
                return []
            # the gap between two averages of a random walk grows with the square root of their spans
            out.append(min(max(gap / (vol * math.sqrt((slow - fast) / 4)), -2.0), 2.0))
        return out

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        s = self.scores(ctx)
        if not s:
            return []
        score = sum(s) / len(s)
        out: list[Signal] = []
        if ctx.trade is not None:
            if score * ctx.trade.side > self.p["leave"]:
                return []
            why = Rationale()
            why.note(f"The blended trend score fell back to {score:+.1f}: the trend has faded")
            out.append(self.exit(ctx, why))
        if abs(score) < self.p["enter"]:
            return out
        side = 1 if score > 0 else -1
        atr = float(ctx.ind("atr", 20)[-1])
        if not math.isfinite(atr) or atr <= 0:
            return out
        agree = sum(1 for x in s if x * side > 0)
        why = Rationale()
        why.note(f"{agree} of {len(s)} trend speeds point {'up' if side > 0 else 'down'} "
                 f"(blended score {score:+.1f}, {self.p['enter']:g} needed)")  # fmt: skip
        why.note(
            f"Stop {self.p['stop_atr']:g} ATR away, so a wilder market automatically gets a smaller position"
        )
        out.append(self.entry(ctx, side, stop=ctx.close - side * self.p["stop_atr"] * atr, why=why,
                              confidence=0.45 + 0.05 * agree,
                              exit_plan="Closed when the blended trend score fades, or at the stop."))  # fmt: skip
        return out


class LateDayMomentum(Strategy):
    """S14: the last half hour of the stock-market day tends to follow the rest of the day (dealer hedging)."""

    id = "s14_late_day_momentum"
    name = "Late-day momentum"
    description = ("Half an hour before the US stock market closes, checks how far the index has moved since "
                   "yesterday's close. After a clear move it trades the same way and is out at the close.")  # fmt: skip
    evidence_grade = "moderate"
    family = "breakout_intraday"
    asset_classes = frozenset({"index"})
    timeframes = frozenset({"M30"})
    suitable_regimes = ANY_REGIME  # the size of the day's own move decides
    expectation = ("At most one trade a day, held for 30 minutes. The edge per trade is tiny, so your broker's spread "
                   "decides whether anything is left.")  # fmt: skip
    params = (
        Param("min_move", 0.5, 0.0, 1.5, help="Day's move needed, in typical (20-day) daily moves"),
        Param("stop_atr", 2.0, 1.0, 4.0, help="Stop distance in 30-minute ATR(20)"),
        Param("close", "16:00", help="Cash-market close, exchange time"),
        Param("tz", "America/New_York", help="Exchange time zone"),
    )

    def warmup(self) -> int:
        return 100

    def close_by(self, signalled: datetime) -> datetime | None:
        tz = ZoneInfo(self.p["tz"])
        return datetime.combine(signalled.astimezone(tz).date(), _hm(self.p["close"]), tz)

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        end = ctx.time.astimezone(ZoneInfo(self.p["tz"]))
        close = datetime.combine(end.date(), _hm(self.p["close"]), end.tzinfo)
        if end == close:  # remember each day's cash close; the next day's move is measured from it
            closes = ctx.state.setdefault("closes", [])
            closes.append((end.date(), ctx.close))
            del closes[:-22]
        if ctx.trade is not None:
            if end >= close or ctx.trade.opened_at < ctx.t - 1:
                why = Rationale()
                why.note("The stock market has closed: ending the late-day trade")
                return [self.exit(ctx, why)]
            return []
        if end == close:
            return []
        if end != close - timedelta(minutes=30):
            return []
        closes = ctx.state.get("closes", [])
        if len(closes) < 6 or (end.date() - closes[-1][0]).days > 4:
            return []  # too little history, or the last close is missing
        typical = float(np.mean([abs(b[1] - a[1]) for a, b in pairwise(closes)]))
        move = ctx.close - closes[-1][1]
        atr = float(ctx.ind("atr", 20)[-1])
        if typical <= 0 or not math.isfinite(atr) or atr <= 0 or abs(move) < self.p["min_move"] * typical:
            return []
        side = 1 if move > 0 else -1
        why = Rationale()
        why.note(f"{'Up' if side > 0 else 'Down'} {self.px(ctx, abs(move))} since yesterday's close, "
                 f"{abs(move) / typical:.1f}x a typical day")  # fmt: skip
        why.note("Option dealers and leveraged funds often have to trade the same way into the close")
        return [self.entry(ctx, side, stop=ctx.close - side * self.p["stop_atr"] * atr, why=why, confidence=0.45,
                           exit_plan="Closed when the stock market closes, 30 minutes later, or at the stop.")]  # fmt: skip
