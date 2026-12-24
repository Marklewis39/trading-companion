"""Trend-following strategies: the best-evidenced family (S1, S2, S3) and the FX carry filter (S7)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from app.domain import Timeframe
from app.strategies.base import ANY_REGIME, Param, Rationale, Signal, Strategy
from app.strategies.context import StrategyContext

FX_GOLD_INDEX_CRYPTO = frozenset(
    {"fx", "metal", "index", "energy", "crypto_spot", "crypto_perp", "crypto_cfd"}
)


class TurtleBreakout(Strategy):
    """S1: Donchian channel breakout (Turtle rules)."""

    id = "s1_turtle"
    name = "Turtle breakout"
    description = ("Buys when price closes above its highest high of the last 55 days (or 20 days in System 1) and "
                   "sells on the mirror image. Exits on an opposite 20-day (10-day) break or a 2 ATR stop.")  # fmt: skip
    evidence_grade = "strong"
    family = "trend"
    asset_classes = FX_GOLD_INDEX_CRYPTO
    timeframes = frozenset({"D1", "H4"})
    suitable_regimes = frozenset(
        {"trend", "range", "unclear"}
    )  # breakouts start from ranges; skip only chaos
    expectation = ("Wins only 30-40% of trades and can lose for months; the few big trends pay for the many small "
                   "losses. Only worth it if you can sit through long losing streaks.")  # fmt: skip
    params = (
        Param("system", 2, choices=(1, 2), help="System 1: 20-bar entry, 10-bar exit; System 2: 55 / 20"),
        Param("stop_atr", 2.0, 1.0, 4.0, help="Stop distance in N (ATR 20)"),
        Param("skip_after_win", True, help="System 1 only: skip a breakout if the last one was a winner"),
    )

    @property
    def lens(self) -> tuple[int, int]:
        return (20, 10) if self.p["system"] == 1 else (55, 20)

    def warmup(self) -> int:
        return self.lens[0] + 21

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        entry_n, exit_n = self.lens
        why = Rationale()
        c = ctx.close
        if ctx.trade is not None:
            if ctx.trade.side > 0 and c < ctx.lowest(exit_n, skip=1):
                why.note(f"Price closed below the {exit_n}-bar low: the trend has ended (Turtle exit)")
                return [self.exit(ctx, why)]
            if ctx.trade.side < 0 and c > ctx.highest(exit_n, skip=1):
                why.note(f"Price closed above the {exit_n}-bar high: the downtrend has ended (Turtle exit)")
                return [self.exit(ctx, why)]
            return []
        hi, lo = ctx.highest(entry_n, skip=1), ctx.lowest(entry_n, skip=1)
        side = 1 if c > hi else (-1 if c < lo else 0)
        if not side:
            return []
        if (
            self.p["system"] == 1
            and self.p["skip_after_win"]
            and ctx.last_trade is not None
            and ctx.last_trade.win
        ):
            return []  # System 1 rule: the previous breakout worked, so this one is skipped
        n = float(ctx.ind("atr", 20)[-1])
        if not math.isfinite(n) or n <= 0:
            return []
        word = "high" if side > 0 else "low"
        why.note(f"Price closed {'above' if side > 0 else 'below'} the {entry_n}-bar {word} "
                 f"({self.px(ctx, hi if side > 0 else lo)})")  # fmt: skip
        why.note(f"Stop {self.p['stop_atr']:g} N away (N = 20-bar ATR = {self.px(ctx, n)})")
        stop = c - side * self.p["stop_atr"] * n
        adx = float(ctx.ind("dmi", 14, key="adx")[-1])
        conf = 0.55 + (0.1 if math.isfinite(adx) and adx > 25 else 0.0)
        if math.isfinite(adx) and adx > 25:
            why.note(f"Trend strength (ADX {adx:.0f}) is strong")
        return [self.entry(ctx, side, stop=stop, why=why, confidence=conf,
                           exit_plan=f"Exit on a close beyond the opposite {exit_n}-bar channel, or at the stop.")]  # fmt: skip


class TimeSeriesMomentum(Strategy):
    """S2: trade in the direction of the last 3/6/12 months' return, reviewed once a week."""

    id = "s2_tsmom"
    name = "Time-series momentum"
    description = ("Looks at how much the market has moved over the last 3, 6 and 12 months. If most say up, it "
                   "buys; if most say down, it sells. Reviewed once a week; positions are sized by volatility.")  # fmt: skip
    evidence_grade = "strong"
    family = "trend"
    asset_classes = FX_GOLD_INDEX_CRYPTO
    timeframes = frozenset({"D1"})
    suitable_regimes = ANY_REGIME  # its own 3-12 month lookbacks are the regime filter
    expectation = ("Slow: trades a few times a year per market. Works across many markets together, much less "
                   "reliably on one. Gives back profit at turning points.")  # fmt: skip
    params = (
        Param("lookbacks", (63, 126, 252), help="Return windows in bars (3, 6, 12 months of daily bars)"),
        Param(
            "stop_atr",
            3.0,
            1.5,
            6.0,
            help="Protective stop in ATR(20); also sets the size via the risk manager",
        ),
    )

    def warmup(self) -> int:
        return int(max(self.p["lookbacks"])) + 2

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        t = ctx.t
        week = ctx.f.close_time[t].isocalendar()[:2]
        if ctx.f.close_time[t - 1].isocalendar()[:2] == week:
            return []  # rebalance on the first bar of each week only
        c = ctx.c
        votes = [int(np.sign(c[-1] - c[-1 - n])) for n in self.p["lookbacks"] if len(c) > n]
        total = sum(votes)
        side = 1 if total > 0 else (-1 if total < 0 else 0)
        cur = 0 if ctx.trade is None else ctx.trade.side
        if side == cur:
            return []
        why = Rationale()
        out: list[Signal] = []
        if cur:
            why.note("Momentum has turned: closing the old position at the weekly review")
            out.append(self.exit(ctx, why))
            why = Rationale()
        if not side:
            return out
        names = {63: "3-month", 126: "6-month", 252: "12-month"}
        agree = [
            names.get(n, f"{n}-bar") for n, v in zip(self.p["lookbacks"], votes, strict=False) if v == side
        ]
        why.note(f"The {', '.join(agree)} return{'s are' if len(agree) > 1 else ' is'} "
                 f"{'positive' if side > 0 else 'negative'} ({len(agree)} of {len(votes)})")  # fmt: skip
        n_atr = float(ctx.ind("atr", 20)[-1])
        stop = ctx.close - side * self.p["stop_atr"] * n_atr
        conf = 0.5 + 0.1 * (len(agree) - 1)
        out.append(self.entry(ctx, side, stop=stop, why=why, confidence=conf,
                              exit_plan="Reviewed every week: closed or reversed when momentum turns."))  # fmt: skip
        return out


class CryptoTrend(Strategy):
    """S15: hold a coin only while it trades above its price of four weeks ago. Never sells short."""

    id = "s15_crypto_trend"
    name = "Crypto trend (buy only)"
    description = ("Once a day, compares a coin's price with four weeks earlier. It buys while the price is higher and "
                   "steps aside when it is lower. It never bets on a fall.")  # fmt: skip
    evidence_grade = "moderate"
    family = "trend"
    asset_classes = frozenset({"crypto_spot", "crypto_perp", "crypto_cfd"})
    timeframes = frozenset({"D1"})
    suitable_regimes = ANY_REGIME  # the four-week change is its own filter
    expectation = ("Loses on more trades than it wins, and can go a year or more without a gain. In our test "
                   "nearly half the gain came in 2021, and it has been weak since 2025.")  # fmt: skip
    params = (
        Param("lookback", 28, 7, 180, help="Days to look back"),
        Param("stop_atr", 4.0, 2.0, 8.0, help="Protective stop in ATR(20); also sets the size"),
        # the account's own safety rule refuses crypto stops more than 10% away, and the fill can move a little
        Param(
            "max_stop", 0.09, 0.04, 0.1, help="Never place the stop further away than this share of the price"
        ),
    )

    def warmup(self) -> int:
        return max(int(self.p["lookback"]) + 1, 40)

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        n = int(self.p["lookback"])
        move = float(ctx.c[-1] / ctx.c[-1 - n] - 1)
        why = Rationale()
        if ctx.trade is not None:
            if move > 0:
                return []
            why.note(f"The price is no longer above its level {n} days ago ({move:+.1%}): stepping aside")
            return [self.exit(ctx, why)]
        atr = float(ctx.ind("atr", 20)[-1])
        if move <= 0 or not np.isfinite(atr) or atr <= 0:
            return []
        why.note(f"The price is {move:.1%} above its level {n} days ago")
        gap = min(self.p["stop_atr"] * atr, self.p["max_stop"] * ctx.close)
        why.note(f"Stop {gap / ctx.close:.1%} below the price")
        return [self.entry(ctx, 1, stop=ctx.close - gap, why=why, confidence=0.5,
                           exit_plan=f"Closed when the price falls below its level {n} days earlier, or at the stop.")]  # fmt: skip


class MaPullback(Strategy):
    """S3: buy pullbacks to the 20/50 EMA in an EMA200 uptrend (mirror for downtrends)."""

    id = "s3_ma_pullback"
    name = "Moving-average trend pullback"
    description = ("When the daily trend is up (price above the 200-day average and the 50 above the 200), waits "
                   "for price to dip to the 20/50 average zone and buys the first strong close back up. Stop "
                   "below the swing low, first target 2R, then a trailing stop.")  # fmt: skip
    evidence_grade = "moderate"
    family = "trend"
    asset_classes = FX_GOLD_INDEX_CRYPTO | {"stock"}
    timeframes = frozenset({"H1", "H4", "D1"})
    suitable_regimes = frozenset({"trend"})
    expectation = "Roughly 40-50% winners with 2R targets; it sits out ranges and sharp reversals."
    params = (
        Param("stop_atr", 1.5, 0.8, 3.0, help="Stop when no usable swing low: this many ATR"),
        Param("target_r", 2.0, 1.0, 4.0, help="Target in multiples of the risk"),
        Param("trail_atr", 3.0, 2.0, 5.0, help="Chandelier trailing stop: ATR below the highest high"),
    )

    def warmup(self) -> int:
        return 210

    def _bias(self, ctx: StrategyContext) -> tuple[int, str]:
        if Timeframe.D1 in ctx.f.higher and ctx.f.timeframe != "D1":
            i = ctx.f.htf_index(Timeframe.D1, ctx.t)
            if i < 200:
                return 0, ""
            key = ("_d1_ema", 50)
            cl = ctx.f.htf_close(Timeframe.D1)
            if key not in ctx.f._ind:
                from app.analysis.indicators.functions import ema

                ctx.f._ind[key] = (ema(cl, 50), ema(cl, 200))
            e50, e200 = ctx.f._ind[key]
            px, a, b = cl[i], e50[i], e200[i]
            where = "daily"
        else:
            px, a, b = ctx.close, ctx.ind("ema", 50)[-1], ctx.ind("ema", 200)[-1]
            where = ctx.f.timeframe
        if px > b and a > b:
            return 1, f"Uptrend on the {where} chart: price and the 50 EMA are above the 200 EMA"
        if px < b and a < b:
            return -1, f"Downtrend on the {where} chart: price and the 50 EMA are below the 200 EMA"
        return 0, ""

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        a = ctx.atr
        if ctx.trade is not None:
            tr = ctx.trade
            if not tr.filled:
                return []
            since = ctx.t - tr.opened_at
            why = Rationale()
            if tr.side > 0:
                level = ctx.highest(since + 1) - self.p["trail_atr"] * a
                if ctx.close < level:
                    why.note(f"Price closed below the trailing stop ({self.px(ctx, level)}, {self.p['trail_atr']:g} ATR "
                             "under the highest high since entry)")  # fmt: skip
                    return [self.exit(ctx, why)]
            else:
                level = ctx.lowest(since + 1) + self.p["trail_atr"] * a
                if ctx.close > level:
                    why.note(f"Price closed above the trailing stop ({self.px(ctx, level)})")
                    return [self.exit(ctx, why)]
            return []
        side, text = self._bias(ctx)
        if not side:
            return []
        why = Rationale()
        why.note(text)
        e20, e50 = float(ctx.ind("ema", 20)[-1]), float(ctx.ind("ema", 50)[-1])
        zone_top, zone_bot = max(e20, e50), min(e20, e50)
        o, c = float(ctx.o[-1]), ctx.close
        if side > 0:
            dipped = ctx.lowest(3) <= zone_top + 0.1 * a and ctx.lowest(3) >= zone_bot - a
            ok = why.check(dipped, f"Price dipped into the 20/50 EMA zone ({self.px(ctx, zone_bot)}-"
                                   f"{self.px(ctx, zone_top)})") and why.check(c > o and c > e20,
                                   "This bar closed up, back above the 20 EMA")  # fmt: skip
        else:
            dipped = ctx.highest(3) >= zone_bot - 0.1 * a and ctx.highest(3) <= zone_top + a
            ok = why.check(dipped, f"Price rallied into the 20/50 EMA zone ({self.px(ctx, zone_bot)}-"
                                   f"{self.px(ctx, zone_top)})") and why.check(c < o and c < e20,
                                   "This bar closed down, back below the 20 EMA")  # fmt: skip
        if not ok:
            return []
        swing = ctx.lowest(10) - 0.1 * a if side > 0 else ctx.highest(10) + 0.1 * a
        dist = abs(c - swing)
        if 0.5 * a <= dist <= 3 * a:
            stop, how = swing, "beyond the recent swing"
        else:
            stop, how = c - side * self.p["stop_atr"] * a, f"{self.p['stop_atr']:g} ATR away"
        why.note(f"Stop {how} at {self.px(ctx, stop)}")
        target = c + side * self.p["target_r"] * abs(c - stop)
        return [self.entry(ctx, side, stop=stop, targets=[target], why=why, confidence=0.55,
                           exit_plan=f"Target {self.p['target_r']:g}R, then trail {self.p['trail_atr']:g} ATR from "
                                     "the best price (chandelier).")]  # fmt: skip


class CarryTilt(Strategy):
    """S7: not a strategy on its own. Nudges other FX signals toward the side that earns overnight swap."""

    id = "s7_carry"
    name = "Carry tilt (FX swap filter)"
    description = ("Checks what holding a trade overnight costs or earns (swap). Signals that would earn swap get a "
                   "small boost; signals that pay a lot of swap get marked down. Never trades by itself.")  # fmt: skip
    evidence_grade = "moderate"
    family = "carry"
    kind = "filter"
    asset_classes = frozenset({"fx"})
    timeframes = frozenset({"H1", "H4", "D1"})
    suitable_regimes = ANY_REGIME
    expectation = "A small tilt only: at retail sizes swap rarely decides a trade."
    params = (Param("weight", 0.1, 0.0, 0.3, help="Confidence added or removed"),)

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        return []

    def adjust(self, s: Signal, swap: tuple[float, float] | None) -> Signal:
        if swap is None or s.kind != "entry":
            return s
        earn = swap[0] if s.side == "buy" else swap[1]
        if earn == 0:
            return s
        w = self.p["weight"] * (1 if earn > 0 else -1)
        note = ("Holding this overnight earns swap (carry is on your side)" if earn > 0
                else "Holding this overnight costs swap (carry works against it)")  # fmt: skip
        upd: dict[str, Any] = {"confidence": round(min(max(s.confidence + w, 0.0), 1.0), 3),
                               "rationale": [*s.rationale, note]}  # fmt: skip
        return s.model_copy(update=upd)
