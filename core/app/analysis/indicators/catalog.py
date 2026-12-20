"""Indicator catalog: what each indicator is, how much history it needs, and a plain-English explanation
for the UI's "What does this mean?" panels."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Category(StrEnum):
    TREND = "trend"
    MOMENTUM = "momentum"
    VOLATILITY = "volatility"
    VOLUME = "volume"
    LEVELS = "levels"


@dataclass(frozen=True)
class IndicatorInfo:
    key: str
    name: str
    category: Category
    defaults: dict[str, Any]
    warmup: Callable[[dict[str, Any]], int]
    explanation: str
    uses_volume: bool = False
    family: str = ""  # indicators in the same family carry similar information
    outputs: tuple[str, ...] = field(default=())

    def warmup_bars(self, **params: Any) -> int:
        """Bars needed before values can be trusted (and match charting platforms)."""
        return self.warmup({**self.defaults, **params})


def _p(name: str) -> Callable[[dict[str, Any]], int]:
    return lambda p: int(p[name])


def _wilder(name: str, factor: int = 10) -> Callable[[dict[str, Any]], int]:
    return lambda p: factor * int(p[name]) + 1


CATALOG: dict[str, IndicatorInfo] = {
    i.key: i
    for i in [
        IndicatorInfo(
            "sma", "Simple moving average", Category.TREND, {"n": 20}, _p("n"),
            "The average closing price of the last N bars. Price above a rising average suggests an uptrend; "
            "it reacts slowly, so it confirms trends rather than predicting them.",
        ),
        IndicatorInfo(
            "ema", "Exponential moving average", Category.TREND, {"n": 20}, lambda p: 4 * int(p["n"]),
            "Like the simple average but gives recent prices more weight, so it turns sooner. Common lengths: "
            "20 (short-term), 50 (medium) and 200 (long-term trend).",
        ),
        IndicatorInfo(
            "rsi", "Relative Strength Index", Category.MOMENTUM, {"n": 14}, _wilder("n", 18),
            "Compares recent gains with recent losses on a 0-100 scale. Above 70 is often called overbought "
            "and below 30 oversold, but in a strong trend RSI can stay there for a long time.",
            family="oscillator", outputs=("rsi",),
        ),
        IndicatorInfo(
            "macd", "MACD", Category.MOMENTUM, {"fast": 12, "slow": 26, "signal": 9}, lambda p: 4 * int(p["slow"]) + int(p["signal"]),
            "The gap between a fast and a slow moving average. When the MACD line crosses above its signal "
            "line, momentum is turning up. PPO is the same idea in percent, so it compares across markets.",
            outputs=("macd", "signal", "hist", "ppo"),
        ),
        IndicatorInfo(
            "bollinger", "Bollinger Bands", Category.VOLATILITY, {"n": 20, "mult": 2.0}, _p("n"),
            "A moving average with bands two standard deviations above and below. Narrow bands mean a quiet "
            "market that often comes before a big move; touching a band is not by itself a signal.",
            outputs=("mid", "upper", "lower", "pct_b", "bandwidth"),
        ),
        IndicatorInfo(
            "atr", "Average True Range", Category.VOLATILITY, {"n": 14}, _wilder("n"),
            "How far price typically moves in one bar, in price units. It sets sensible stop distances and "
            "position sizes: a wider ATR means a wider stop and a smaller position.",
        ),
        IndicatorInfo(
            "dmi", "ADX / DMI", Category.TREND, {"n": 14, "adx_smoothing": 14}, lambda p: 150,
            "ADX measures how strong a trend is (not its direction): above 25 is trending, below 20 is "
            "ranging. +DI above -DI means buyers are in control, the opposite means sellers.",
            outputs=("plus_di", "minus_di", "adx"),
        ),
        IndicatorInfo(
            "stochastic", "Stochastic", Category.MOMENTUM, {"k_period": 14, "k_smooth": 3, "d_period": 3},
            lambda p: int(p["k_period"]) + int(p["k_smooth"]) + int(p["d_period"]),
            "Where the close sits inside the recent high-low range, 0-100. Above 80 means closing near the "
            "highs, below 20 near the lows. It carries the same information as RSI and Williams %R.",
            family="oscillator", outputs=("k_raw", "k", "d"),
        ),
        IndicatorInfo(
            "williams_r", "Williams %R", Category.MOMENTUM, {"n": 14}, _p("n"),
            "The stochastic turned upside down (0 to -100). Do not count it as a separate confirmation next "
            "to RSI or the stochastic.",
            family="oscillator",
        ),
        IndicatorInfo(
            "donchian", "Donchian channel", Category.TREND, {"n": 20}, lambda p: int(p["n"]) + 1,
            "The highest high and lowest low of the previous N bars. A close above the top is a breakout to "
            "a new N-bar high, the classic trend-following entry.",
            outputs=("upper", "lower", "mid"),
        ),
        IndicatorInfo(
            "keltner", "Keltner channel", Category.VOLATILITY, {"n": 20, "atr_n": 10, "mult": 2.0},
            lambda p: max(4 * int(p["n"]), 10 * int(p["atr_n"])),
            "An exponential average with bands set by ATR. The slope of the middle line shows the trend; a "
            "close outside the bands can start a new move.",
            outputs=("mid", "upper", "lower"),
        ),
        IndicatorInfo(
            "ichimoku", "Ichimoku cloud", Category.TREND, {"tenkan": 9, "kijun": 26, "senkou_b": 52},
            lambda p: int(p["senkou_b"]) + int(p["kijun"]),
            "Several averages of recent highs and lows. Price above the cloud suggests an uptrend, below it a "
            "downtrend, inside it no clear trend. The cloud drawn ahead of price is only a picture of today's "
            "values; the bot never treats it as a forecast.",
            outputs=("tenkan", "kijun", "span_a", "span_b", "span_a_now", "span_b_now"),
        ),
        IndicatorInfo(
            "psar", "Parabolic SAR", Category.TREND, {"start": 0.02, "inc": 0.02, "max_af": 0.2}, lambda p: 50,
            "Dots that trail price and speed up as a trend continues. Dots below price mean uptrend; when "
            "price crosses the dots they flip. Works in trends, whipsaws in ranges.",
        ),
        IndicatorInfo(
            "vwap", "VWAP", Category.VOLUME, {}, lambda p: 1,
            "The average price paid today, weighted by volume. Big traders compare their fills with it. On "
            "forex and CFDs only tick counts are available, so treat it as approximate.",
            uses_volume=True,
        ),
        IndicatorInfo(
            "obv", "On-balance volume", Category.VOLUME, {}, lambda p: 1,
            "Adds volume on up bars and subtracts it on down bars. Only the direction of the line matters: "
            "rising OBV with flat price can hint at buying pressure. Approximate on forex and CFDs.",
            uses_volume=True,
        ),
        IndicatorInfo(
            "pivots", "Pivot points", Category.LEVELS, {"method": "standard"}, lambda p: 1,
            "Support and resistance levels worked out from the previous day's (or week's) high, low and "
            "close. They stay fixed for the whole period. Treat them as zones, not exact turning points.",
        ),
        IndicatorInfo(
            "fibonacci", "Fibonacci levels", Category.LEVELS, {}, lambda p: 1,
            "Lines at 23.6%, 38.2%, 50%, 61.8% and 78.6% of the last confirmed swing, where pullbacks often "
            "pause. They are a map of possible zones, not a prediction.",
        ),
        IndicatorInfo(
            "realized_vol", "Realised volatility", Category.VOLATILITY, {"n": 20}, lambda p: int(p["n"]) + 1,
            "How much price has actually been moving, as a yearly percentage. Useful for comparing how risky "
            "different markets are right now.",
        ),
        IndicatorInfo(
            "percent_rank", "Percentile rank", Category.VOLATILITY, {"n": 252}, lambda p: int(p["n"]) + 1,
            "How today's value compares with the past N values, 0-100. ATR at the 90th percentile means "
            "volatility is higher than 90% of the recent past.",
        ),
        IndicatorInfo(
            "fractals", "Swing points (fractals)", Category.LEVELS, {"n": 2}, lambda p: 2 * int(p["n"]) + 1,
            "A swing high is a bar with lower highs on both sides. It is only confirmed N bars later, so the "
            "bot waits for that before using it.",
        ),
    ]
}  # fmt: skip


def volume_quality(asset_class: str) -> str:
    """'real' for exchange-traded volume (crypto, stocks), 'tick' for FX/CFD tick counts (approximate)."""
    return "real" if asset_class in {"crypto_spot", "crypto_perp", "stock"} else "tick"
