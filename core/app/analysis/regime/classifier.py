"""Market regime per bar: trend / range / unclear, its direction, and the volatility state (T11).

Five votes (practitioner thresholds; tune only in T14 walk-forward, never in-sample):

| Signal                         | Trending          | Ranging   |
|--------------------------------|-------------------|-----------|
| ADX(14)                        | > 25 (stay > 20)  | < 20      |
| Kaufman efficiency ratio (10)  | > 0.35            | < 0.20    |
| Choppiness index (14)          | < 38.2            | > 61.8    |
| EMA50 slope, ATR per bar       | abs > 0.1         | about 0   |
| Hurst exponent (rolling 128)   | > 0.55            | < 0.45    |

A state is entered when at least ``need`` votes pass the strict (enter) thresholds and kept while at least ``need``
pass the looser (stay) thresholds: hysteresis. After a change the state is held for at least ``dwell`` bars.

Everything is causal: the value at bar t uses bars 0..t only, so a prefix run equals the full run cut at t.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
import pandas as pd

from app.analysis.indicators.functions import atr, dmi, ema, percent_rank, sma
from app.analysis.structure.base import Bars
from app.analysis.structure.swings import swings
from app.analysis.structure.trend import labels, pullback_extreme, swing_trend

Arr = np.ndarray[Any, np.dtype[np.float64]]
Regime = Literal["trend", "range", "unclear"]
Volatility = Literal["low", "normal", "high", "extreme"]
REGIMES: tuple[Regime, ...] = ("trend", "range", "unclear")
VOL_STATES: tuple[Volatility, ...] = ("low", "normal", "high", "extreme")


@dataclass(frozen=True)
class Thresholds:
    """(enter, stay) pairs. Trend: value above (choppiness: below) the number. Range: the other way."""

    adx_trend: tuple[float, float] = (25.0, 20.0)
    adx_range: tuple[float, float] = (20.0, 25.0)
    er_trend: tuple[float, float] = (0.35, 0.25)
    er_range: tuple[float, float] = (0.20, 0.30)
    chop_trend: tuple[float, float] = (38.2, 50.0)
    chop_range: tuple[float, float] = (61.8, 50.0)
    slope_trend: tuple[float, float] = (0.10, 0.05)
    slope_range: tuple[float, float] = (0.03, 0.06)
    hurst_trend: tuple[float, float] = (0.55, 0.50)
    hurst_range: tuple[float, float] = (0.45, 0.50)


@dataclass(frozen=True)
class RegimeSettings:
    need: int = 3  # votes out of 5
    dwell: int = (
        8  # bars a new state is held before changing again (5 gave ~6 flips per 100 random-walk bars)
    )
    er_n: int = 10
    chop_n: int = 14
    adx_n: int = 14
    ema_n: int = 50
    slope_bars: int = 5  # EMA slope measured over this many bars
    hurst_window: int = 128
    vol_window: int = 252
    vol_cuts: tuple[float, float, float] = (
        20.0,
        80.0,
        95.0,
    )  # ATR percentile: low < 20 < normal < 80 < high < 95
    hold_bars: int = 10  # "holding above MA20" looks at this many closes
    thresholds: Thresholds = field(default_factory=Thresholds)


# ---------------------------------------------------------------- the five signals


def efficiency_ratio(close: Arr, n: int = 10) -> Arr:
    """Kaufman efficiency ratio: net move over n bars / sum of bar-to-bar moves (1 = straight line, 0 = noise)."""
    c = np.asarray(close, dtype=float)
    out = np.full(c.size, np.nan)
    if c.size <= n:
        return out
    net = np.abs(c[n:] - c[:-n])
    step = np.abs(np.diff(c))
    path = np.convolve(step, np.ones(n), mode="valid")  # sums of n consecutive steps
    with np.errstate(divide="ignore", invalid="ignore"):
        out[n:] = np.where(path > 0, net / path, 0.0)
    return out


def choppiness(high: Arr, low: Arr, close: Arr, n: int = 14) -> Arr:
    """Choppiness index: 100 * log10(sum TR / (highest high - lowest low)) / log10(n). High = sideways."""
    h, lo, c = (np.asarray(x, dtype=float) for x in (high, low, close))
    tr = atr(h, lo, c, 1)
    s = pd.Series(tr)
    tr_sum = s.rolling(n).sum().to_numpy()
    span = pd.Series(h).rolling(n).max().to_numpy() - pd.Series(lo).rolling(n).min().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        out: Arr = 100.0 * np.log10(tr_sum / span) / np.log10(n)
    out[~np.isfinite(out)] = np.nan
    return out


def ema_slope_atr(close: Arr, atr_: Arr, n: int = 50, bars: int = 5) -> Arr:
    """Change of EMA(n) per bar, averaged over ``bars`` bars, in ATR units."""
    e = ema(close, n)
    out = np.full(e.size, np.nan)
    if e.size > bars:
        with np.errstate(divide="ignore", invalid="ignore"):
            out[bars:] = (e[bars:] - e[:-bars]) / bars / atr_[bars:]
    out[: n + bars] = np.nan  # EMA warm-up
    return out


def hurst(close: Arr, window: int = 128, lags: tuple[int, ...] = (2, 4, 8, 16)) -> Arr:
    """Rolling Hurst exponent from how the spread of log-price changes grows with the lag:
    std(x[t] - x[t-L]) ~ L**H. 0.5 = random walk, above = trending, below = mean-reverting."""
    x = np.log(np.asarray(close, dtype=float))
    n = x.size
    out = np.full(n, np.nan)
    if n < window + max(lags):
        return out
    logs = []
    for lag in lags:
        d = np.full(n, np.nan)
        d[lag:] = x[lag:] - x[:-lag]
        sd = np.sqrt(
            pd.Series(d * d).rolling(window).mean().to_numpy()
        )  # RMS, not demeaned: demeaning biases H low
        with np.errstate(divide="ignore"):
            logs.append(np.log(sd))
    y = np.vstack(logs)  # lags x n
    lx = np.log(np.asarray(lags, dtype=float))
    lx = lx - lx.mean()
    slope = (lx[:, None] * (y - y.mean(axis=0))).sum(axis=0) / (lx**2).sum()
    out[:] = slope
    out[~np.isfinite(out)] = np.nan
    return out


# ---------------------------------------------------------------- classifier


@dataclass
class RegimeSeries:
    """Per-bar regime output. Arrays have one entry per bar; ``label`` strings are what the UI shows."""

    regime: list[Regime]
    direction: np.ndarray[Any, np.dtype[np.int8]]  # +1 up, -1 down, 0 none (only set in a trend)
    volatility: list[Volatility]
    vol_pct: Arr  # ATR(14) percentile over the last 252 bars
    phase: np.ndarray[Any, np.dtype[np.int8]]  # +1 moving with the trend, -1 pulling back (T10 structure)
    holding_ma20: np.ndarray[Any, np.dtype[np.bool_]]  # closes holding on the trend side of the 20 SMA
    structure: np.ndarray[Any, np.dtype[np.int8]]  # HH/HL (+1) vs LH/LL (-1) from T10, any regime
    votes_trend: np.ndarray[Any, np.dtype[np.int8]]
    votes_range: np.ndarray[Any, np.dtype[np.int8]]
    signals: dict[str, Arr]

    def __len__(self) -> int:
        return len(self.regime)

    def label(self, t: int = -1) -> str:
        """trend_up / trend_down / range / unclear (choppy) / chaotic."""
        r, v = self.regime[t], self.volatility[t]
        if r == "trend":
            return "trend_up" if self.direction[t] > 0 else "trend_down"
        if v == "extreme":
            return "chaotic"
        return r

    def volatile_trend(self, t: int = -1) -> bool:
        """A trend whose closes hold the 20 SMA while volatility is high: breakout and flag setups suit it."""
        return (
            self.regime[t] == "trend"
            and bool(self.holding_ma20[t])
            and self.volatility[t] in ("high", "extreme")
        )

    def tradeable(self, t: int = -1) -> bool:
        """Choppy / undecided / chaotic = no trade (all the course videos agree)."""
        return self.label(t) in ("trend_up", "trend_down")

    def flips(self) -> int:
        return sum(1 for a, b in zip(self.regime, self.regime[1:], strict=False) if a != b)


def _count(conds: list[np.ndarray[Any, Any]]) -> np.ndarray[Any, np.dtype[np.int8]]:
    return np.sum(np.vstack(conds), axis=0).astype(np.int8)


def classify(
    df: pd.DataFrame | Bars, settings: RegimeSettings | None = None, *, digits: int = 5
) -> RegimeSeries:
    s = settings or RegimeSettings()
    th = s.thresholds
    b = df if isinstance(df, Bars) else Bars.from_frame(df, digits)
    n = len(b)
    a14 = b.atr
    adx = dmi(b.h, b.l, b.c, s.adx_n)["adx"]
    er = efficiency_ratio(b.c, s.er_n)
    chop = choppiness(b.h, b.l, b.c, s.chop_n)
    slope = ema_slope_atr(b.c, a14, s.ema_n, s.slope_bars)
    hu = hurst(b.c, s.hurst_window)
    sig = {"adx": adx, "er": er, "chop": chop, "slope": slope, "hurst": hu}
    nan = ~np.isfinite(np.vstack(list(sig.values())))
    with np.errstate(invalid="ignore"):
        trend_enter = _count([adx > th.adx_trend[0], er > th.er_trend[0], chop < th.chop_trend[0],
                              np.abs(slope) > th.slope_trend[0], hu > th.hurst_trend[0]])  # fmt: skip
        trend_stay = _count([adx > th.adx_trend[1], er > th.er_trend[1], chop < th.chop_trend[1],
                             np.abs(slope) > th.slope_trend[1], hu > th.hurst_trend[1]])  # fmt: skip
        range_enter = _count([adx < th.adx_range[0], er < th.er_range[0], chop > th.chop_range[0],
                              np.abs(slope) < th.slope_range[0], hu < th.hurst_range[0]])  # fmt: skip
        range_stay = _count([adx < th.adx_range[1], er < th.er_range[1], chop > th.chop_range[1],
                             np.abs(slope) < th.slope_range[1], hu < th.hurst_range[1]])  # fmt: skip

    # direction: EMA50 slope sign and structure (HH/HL vs LH/LL) must agree; held until both agree the other way
    lab = labels(swings(b, 5), b.digits)
    struct = swing_trend(n, lab).astype(int)
    trend_pe, phase, _ = pullback_extreme(b)
    struct = np.where(struct != 0, struct, trend_pe)
    with np.errstate(invalid="ignore"):
        slope_sign = np.where(slope > 0, 1, np.where(slope < 0, -1, 0))

    ma20 = sma(b.c, 20)
    regime: list[Regime] = []
    direction = np.zeros(n, dtype=np.int8)
    holding = np.zeros(n, dtype=bool)
    state: Regime = "unclear"
    since = 10**9
    held = 0
    for t in range(n):
        if slope_sign[t] != 0 and slope_sign[t] == struct[t]:
            held = int(slope_sign[t])
        if nan[:, t].any():
            new: Regime = "unclear"
        elif state == "trend":
            new = "trend" if trend_stay[t] >= s.need else ("range" if range_enter[t] >= s.need else "unclear")
        elif state == "range":
            new = "range" if range_stay[t] >= s.need else ("trend" if trend_enter[t] >= s.need else "unclear")
        else:
            new = (
                "trend" if trend_enter[t] >= s.need else ("range" if range_enter[t] >= s.need else "unclear")
            )
        if new == "trend" and held == 0:
            new = "unclear"  # trending, but slope and structure don't agree on which way yet
        if new != state and since >= s.dwell:
            state, since = new, 0
        else:
            since += 1
        regime.append(state)
        if state == "trend":
            direction[t] = held if held else (direction[t - 1] if t else 0)
            lo = max(0, t - s.hold_bars + 1)
            side = np.sign(b.c[lo : t + 1] - ma20[lo : t + 1]) * direction[t]
            holding[t] = t - lo + 1 == s.hold_bars and bool(np.nanmean(side > 0) >= 0.9)

    pct = percent_rank(a14, s.vol_window)
    lo_c, hi_c, ex_c = s.vol_cuts
    vol: list[Volatility] = []
    for p in pct:
        if not np.isfinite(p):
            vol.append("normal")
        elif p >= ex_c:
            vol.append("extreme")
        elif p >= hi_c:
            vol.append("high")
        elif p < lo_c:
            vol.append("low")
        else:
            vol.append("normal")
    return RegimeSeries(regime, direction, vol, pct, phase.astype(np.int8), holding, struct.astype(np.int8),
                        trend_enter, range_enter, sig)  # fmt: skip


def allows(suitable: tuple[str, ...] | list[str], series: RegimeSeries, t: int = -1) -> bool:
    """Strategy gate for T12: a strategy declares ``suitable_regimes`` (labels such as "trend_up", "trend", "range",
    "volatile_trend"); signals outside them are skipped. An empty list allows any regime."""
    if not suitable:
        return True
    lab = series.label(t)
    have = {lab, series.regime[t]}
    if series.volatile_trend(t):
        have.add("volatile_trend")
    return bool(have & set(suitable))


class RegimeReader:
    """Streaming wrapper: feed closed bars one at a time; keeps the last ``window`` bars and reclassifies."""

    def __init__(self, window: int = 1500, digits: int = 5, settings: RegimeSettings | None = None) -> None:
        self.rows: deque[dict[str, Any]] = deque(maxlen=window)
        self.digits = digits
        self.settings = settings or RegimeSettings()
        self.last: RegimeSeries | None = None

    def update(self, bar: dict[str, Any]) -> str:
        self.rows.append(bar)
        self.last = classify(pd.DataFrame(list(self.rows)), self.settings, digits=self.digits)
        return self.last.label()
