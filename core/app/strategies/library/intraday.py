"""Opening-range breakout (S6)."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.strategies.base import ANY_REGIME, Param, Rationale, Signal, Strategy
from app.strategies.context import StrategyContext


def _hm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


class OpeningRangeBreakout(Strategy):
    id = "s6_orb"
    name = "Opening-range breakout"
    description = ("Marks the high and low of the first 15 minutes after the stock market opens. A close above the "
                   "high buys, a close below the low sells; the stop goes on the other side of the range and the "
                   "trade is closed before the market shuts.")  # fmt: skip
    evidence_grade = "experimental"  # moderate for stocks in play; CFD costs often eat it
    family = "breakout_intraday"
    asset_classes = frozenset({"index", "stock"})
    timeframes = frozenset({"M1", "M5", "M15"})
    suitable_regimes = ANY_REGIME  # the day's own range decides; costs are the real filter
    expectation = ("One trade a day at most. Costs decide whether it pays: it must pass the T14 test on your own "
                   "broker's spreads before it is trusted.")  # fmt: skip
    params = (
        Param("range_minutes", 15, 5, 60, help="Length of the opening range"),
        Param("open", "09:30", help="Cash-market open, local exchange time"),
        Param("close", "16:00", help="Cash-market close, local exchange time"),
        Param("tz", "America/New_York", help="Exchange time zone"),
        Param("last_entry_minutes", 120, 30, 300, help="No new entries this long after the open"),
    )

    def warmup(self) -> int:
        return 20

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        tz = ZoneInfo(self.p["tz"])
        start = ctx.open_time.astimezone(tz)
        end = ctx.time.astimezone(tz)
        day = start.date()
        o = datetime.combine(day, _hm(self.p["open"]), tz)
        rng_end = o + timedelta(minutes=self.p["range_minutes"])
        close = datetime.combine(day, _hm(self.p["close"]), tz)
        st = ctx.state
        if ctx.trade is not None:
            if end >= close - timedelta(minutes=5) or (
                ctx.trade.signal.time and ctx.trade.signal.time.astimezone(tz).date() != day
            ):
                why = Rationale()
                why.note("End of the trading day: closing the opening-range trade")
                return [self.exit(ctx, why)]
            return []
        if start < rng_end:
            if start >= o:  # inside the opening range: track it
                r = st.get("range")
                if r is None or r[0] != day:
                    r = (day, float(ctx.h[-1]), float(ctx.l[-1]))
                st["range"] = (day, max(r[1], float(ctx.h[-1])), min(r[2], float(ctx.l[-1])))
            return []
        r = st.get("range")
        if r is None or r[0] != day or st.get("traded") == day:
            return []
        if end > o + timedelta(minutes=self.p["last_entry_minutes"]) or end >= close:
            return []
        hi, lo = r[1], r[2]
        c = ctx.close
        side = 1 if c > hi else (-1 if c < lo else 0)
        if not side:
            return []
        st["traded"] = day
        why = Rationale()
        why.note(f"Opening range ({self.p['range_minutes']} min after {self.p['open']}): "
                 f"{self.px(ctx, lo)}-{self.px(ctx, hi)}")  # fmt: skip
        why.note(f"Price closed {'above' if side > 0 else 'below'} it")
        stop = lo if side > 0 else hi
        return [self.entry(ctx, side, stop=stop, why=why, confidence=0.45,
                           exit_plan="Stop on the other side of the range; closed before the market shuts.")]  # fmt: skip
