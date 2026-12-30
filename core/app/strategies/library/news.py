"""News strategies (N1-N3), driven by economic releases from T08. All experimental.

Trading the release second itself is excluded on purpose (latency, spread, slippage, broker rules). N4 (earnings
drift, needs consensus EPS data) and N5 (headline sentiment, forward-test only on post-install data) are not built yet.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

from app.news.events import EconomicEvent, Tier
from app.strategies.base import ANY_REGIME, Param, Rationale, Signal, Strategy
from app.strategies.context import StrategyContext

NY = ZoneInfo("America/New_York")


def _sign_for(symbol: str, currency: str) -> int:
    """+1 if good news for ``currency`` should lift this symbol, -1 if it should push it down, 0 if unrelated."""
    s = symbol.upper().replace("/", "").replace(".", "")
    if s.startswith(currency):
        return 1
    if s[3:6] == currency or (currency == "USD" and not s.startswith(("XAU", "XAG")) and "USD" in s):
        return -1
    if currency == "USD" and s.startswith(("XAU", "XAG")):
        return -1  # gold and silver are priced in dollars
    return 0


def _first_range(ctx: StrategyContext, e: EconomicEvent, minutes: int) -> tuple[float, float, float] | None:
    """(high, low, pre-release close) of the first ``minutes`` after the release, once that window has closed."""
    f = ctx.f
    t_open = f.df["ts_open"]
    start, end = e.time_utc, e.time_utc + timedelta(minutes=minutes)
    if ctx.time < end:
        return None
    idx = np.flatnonzero(((t_open >= start) & (t_open < end)).to_numpy())
    idx = idx[idx <= ctx.t]
    if idx.size == 0 or idx[0] == 0:
        return None
    return float(f.bars.h[idx].max()), float(f.bars.l[idx].min()), float(f.bars.c[idx[0] - 1])


class _NewsBase(Strategy):
    family = "news"
    evidence_grade = "experimental"
    timeframes = frozenset({"M1", "M5", "M15"})
    suitable_regimes = ANY_REGIME  # releases move markets in any regime

    def _session_end(self, ctx: StrategyContext) -> bool:
        return ctx.trade is not None and ctx.time.astimezone(NY).hour >= 16

    def close_by(self, signalled: datetime) -> datetime | None:
        at = signalled.astimezone(NY)
        return max(at, at.replace(hour=16, minute=0, second=0, microsecond=0))

    def _candidates(self, ctx: StrategyContext, window: timedelta) -> list[tuple[EconomicEvent, int]]:
        out = []
        for e in ctx.released(window):
            if e.tier is not Tier.ONE or e.value_id in ctx.state.setdefault("done", set()):
                continue
            sgn = _sign_for(ctx.f.symbol, e.currency)
            if sgn:
                out.append((e, sgn))
        return out

    def _spread_ok(self, ctx: StrategyContext) -> bool:
        sp = ctx.f.df["spread"].to_numpy()[: ctx.t + 1]
        if not np.isfinite(sp).any():
            return True  # no spread data: cannot check
        med = float(np.nanmedian(sp[-500:]))
        return not med or not np.isfinite(sp[-1]) or sp[-1] < 1.5 * med


class PostReleaseContinuation(_NewsBase):
    id = "n1_news_continuation"
    name = "Post-release continuation"
    description = ("After a top-tier release that clearly beats or misses forecasts, waits for the first 15 minutes "
                   "to settle and the spread to calm down, then follows the surprise on a close beyond that first "
                   "15-minute range.")  # fmt: skip
    expectation = "Few trades (only big surprises). Unproven: it trades on paper until T14 shows it works."
    params = (
        Param("z_min", 1.0, 0.5, 3.0, help="Minimum surprise size (z-score)"),
        Param("range_minutes", 15, 5, 30, help="First post-release range"),
        Param("wait_max_minutes", 120, 30, 240, help="Give up this long after the release"),
        Param("stop_atr", 1.5, 0.5, 3.0, help="Stop when the range is very wide: this many ATR"),
    )

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        if self._session_end(ctx):
            why = Rationale()
            why.note("Session end: news trades are not held overnight")
            return [self.exit(ctx, why)]
        if ctx.trade is not None:
            return []
        for e, sgn in self._candidates(ctx, timedelta(minutes=self.p["wait_max_minutes"])):
            z = e.z_surprise
            if z is None or abs(z) <= self.p["z_min"]:
                continue
            r = _first_range(ctx, e, self.p["range_minutes"])
            if r is None or not self._spread_ok(ctx):
                continue
            hi, lo, _pre = r
            side = sgn * (1 if z > 0 else -1)
            c = ctx.close
            if (side > 0 and c <= hi) or (side < 0 and c >= lo):
                continue
            ctx.state["done"].add(e.value_id)
            why = Rationale()
            why.note(f"{e.title} ({e.currency}) came out {'better' if z > 0 else 'worse'} than expected "
                     f"(surprise z = {z:+.1f})")  # fmt: skip
            why.note(f"Price closed {'above' if side > 0 else 'below'} the first {self.p['range_minutes']}-minute "
                     f"range ({self.px(ctx, lo)}-{self.px(ctx, hi)})")  # fmt: skip
            stop = lo if side > 0 else hi
            if abs(c - stop) > self.p["stop_atr"] * 2 * ctx.atr:
                stop = c - side * self.p["stop_atr"] * ctx.atr
            return [self.entry(ctx, side, stop=stop, why=why, confidence=0.4 + min(0.2, 0.05 * abs(z)),
                               exit_plan="Stop at the other side of the range; closed at the session end.",
                               event=e.value_id)]  # fmt: skip
        return []


class PostReleaseFade(_NewsBase):
    id = "n2_news_fade"
    name = "Post-release fade"
    description = ("When price jumps a lot on a release that was close to forecasts, bets on the jump fading back "
                   "toward the pre-release price after the first 15 minutes.")  # fmt: skip
    expectation = "Tested against N1; unproven. Paper only until T14."
    params = (
        Param("spike_atr", 2.0, 1.0, 5.0, help="The first range must be at least this many ATR"),
        Param("z_max", 0.5, 0.1, 1.0, help="Only when the surprise was this small"),
        Param("range_minutes", 15, 5, 30),
    )

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        if self._session_end(ctx):
            why = Rationale()
            why.note("Session end: news trades are not held overnight")
            return [self.exit(ctx, why)]
        if ctx.trade is not None:
            return []
        for e, _sgn in self._candidates(ctx, timedelta(minutes=60)):
            if e.z_surprise is None or abs(e.z_surprise) >= self.p["z_max"]:
                continue
            r = _first_range(ctx, e, self.p["range_minutes"])
            if r is None:
                continue
            hi, lo, pre = r
            if hi - lo < self.p["spike_atr"] * ctx.atr:
                continue
            ctx.state["done"].add(e.value_id)
            c = ctx.close
            side = -1 if c > pre else 1
            why = Rationale()
            why.note(f"{e.title} was close to forecast (surprise z = {e.z_surprise:+.1f}) but price jumped "
                     f"{(hi - lo) / ctx.atr:.1f} ATR")  # fmt: skip
            why.note(f"Fading back toward the pre-release price {self.px(ctx, pre)}")
            stop = hi if side < 0 else lo
            if (pre - c) * side <= 0 or (c - stop) * side <= 0:
                continue
            return [self.entry(ctx, side, stop=stop, targets=[pre], why=why, confidence=0.4,
                               exit_plan="Target the pre-release price; closed at the session end.",
                               event=e.value_id)]  # fmt: skip
        return []


class PreFomcDrift(_NewsBase):
    id = "n3_pre_fomc"
    name = "Pre-FOMC drift (control)"
    description = ("Buys US indices at the close before a Fed decision day and sells at 14:00 New York on the day. "
                   "Kept only as a comparison: the published effect seems to have disappeared after 2015.")  # fmt: skip
    kind = "control"
    asset_classes = frozenset({"index"})
    timeframes = frozenset({"M15", "M30", "H1"})
    expectation = "A control, not a trading idea: it never trades live."

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        now = ctx.time.astimezone(NY)
        if ctx.trade is not None:
            if now.hour >= 14 and now.date() == ctx.trade.signal.meta.get("day"):
                why = Rationale()
                why.note("14:00 New York on the Fed decision day: closing")
                return [self.exit(ctx, why)]
            if now.date() > ctx.trade.signal.meta.get("day", now.date()):
                why = Rationale()
                why.note("Fed day has passed: closing")
                return [self.exit(ctx, why)]
            return []
        if not (now.hour == 16 and now.minute == 0):
            return []  # only the bar that closes at the 16:00 New York cash close
        for e in ctx.scheduled(timedelta(hours=30)):
            title = e.title.lower()
            if e.currency != "USD" or not (
                "fomc" in title or "fed interest rate" in title or "federal funds" in title
            ):
                continue
            day = e.time_utc.astimezone(NY).date()
            if day != (now + timedelta(days=1)).date() and not (now.weekday() == 4 and day.weekday() == 0):
                continue
            why = Rationale()
            why.note(f"{e.title} is tomorrow; buying at today's close (control strategy)")
            meta: dict[str, Any] = {"day": day}
            return [self.entry(ctx, 1, stop=ctx.close - 3 * ctx.atr, why=why, confidence=0.3,
                               exit_plan="Sold at 14:00 New York on the decision day.", **meta)]  # fmt: skip
        return []
