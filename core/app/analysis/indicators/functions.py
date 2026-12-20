"""Batch indicator functions: arrays in, arrays out (same length, NaN during warm-up).

Conventions follow TradingView / MT5 / StockCharts:
- EMA: α = 2/(N+1), seeded with the SMA of the first N values.
- Wilder smoothing (RMA): α = 1/N, seeded the same way. Used by RSI, ATR, ADX/DMI.
- Standard deviations are population (divide by N), as charting platforms do.
- Donchian channels exclude the current bar, so a breakout is possible.
- Ichimoku spans are returned as known AT THE BAR CLOSE; the forward shift is for drawing only.
"""

from __future__ import annotations

import math
from typing import Any, Literal

import numpy as np

from . import _kernels as k
from ._kernels import Arr

Ints = np.ndarray[Any, np.dtype[np.int64]]


def _f(x: Any) -> Arr:
    return np.ascontiguousarray(x, dtype=np.float64)


# ---------------------------------------------------------------- moving averages


def sma(x: Any, n: int = 20) -> Arr:
    return k.sma(_f(x), n)


def ema(x: Any, n: int = 20) -> Arr:
    return k.ema_seeded(_f(x), n, 2.0 / (n + 1))


def rma(x: Any, n: int = 14) -> Arr:
    """Wilder's smoothing: S_t = (S_{t-1}·(N−1) + x_t) / N."""
    return k.ema_seeded(_f(x), n, 1.0 / n)


# ---------------------------------------------------------------- momentum


def change(x: Any) -> Arr:
    a = _f(x)
    out = np.full(a.shape[0], np.nan)
    out[1:] = a[1:] - a[:-1]
    return out


def rsi(close: Any, n: int = 14) -> Arr:
    d = change(close)
    gain = np.where(d > 0, d, 0.0)
    loss = np.where(d < 0, -d, 0.0)
    gain[0] = loss[0] = np.nan  # no change on the first bar
    ag, al = rma(gain, n), rma(loss, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = 100.0 - 100.0 / (1.0 + ag / al)
    out = np.where((al == 0) & (ag > 0), 100.0, out)
    return np.where((al == 0) & (ag == 0), 50.0, out) * np.where(np.isnan(ag), np.nan, 1.0)


def macd(close: Any, fast: int = 12, slow: int = 26, signal: int = 9) -> dict[str, Arr]:
    """MACD line, signal and histogram, plus PPO (percentage version, comparable across assets)."""
    ef, es = ema(close, fast), ema(close, slow)
    line = ef - es
    sig = ema(line, signal)
    with np.errstate(divide="ignore", invalid="ignore"):
        ppo = 100.0 * line / es
    return {"macd": line, "signal": sig, "hist": line - sig, "ppo": ppo}


def stochastic(
    high: Any, low: Any, close: Any, k_period: int = 14, k_smooth: int = 3, d_period: int = 3
) -> dict[str, Arr]:
    """Full stochastic: %K raw = 100·(C−LL)/(HH−LL); %K = SMA(raw, k_smooth); %D = SMA(%K, d_period).
    k_smooth=1 gives the fast stochastic, 3 the slow one."""
    hh, ll = k.rolling_max(_f(high), k_period), k.rolling_min(_f(low), k_period)
    rng = hh - ll
    with np.errstate(divide="ignore", invalid="ignore"):
        raw = np.where(rng > 0, 100.0 * (_f(close) - ll) / rng, 50.0) * np.where(np.isnan(rng), np.nan, 1.0)
    kk = sma(raw, k_smooth) if k_smooth > 1 else raw
    return {"k_raw": raw, "k": kk, "d": sma(kk, d_period)}


def williams_r(high: Any, low: Any, close: Any, n: int = 14) -> Arr:
    """−100·(HH−C)/(HH−LL). Same information as the fast stochastic: not an independent confirmation."""
    return stochastic(high, low, close, n, 1, 1)["k_raw"] - 100.0


# ---------------------------------------------------------------- volatility


def true_range(high: Any, low: Any, close: Any) -> Arr:
    return k.true_range(_f(high), _f(low), _f(close))


def atr(high: Any, low: Any, close: Any, n: int = 14) -> Arr:
    return rma(true_range(high, low, close), n)


def bollinger(close: Any, n: int = 20, mult: float = 2.0) -> dict[str, Arr]:
    c = _f(close)
    mid = sma(c, n)
    sd = k.rolling_std(c, n, 0)
    upper, lower = mid + mult * sd, mid - mult * sd
    width = upper - lower
    with np.errstate(divide="ignore", invalid="ignore"):
        pct_b = np.where(width > 0, (c - lower) / width, 0.5) * np.where(np.isnan(width), np.nan, 1.0)
        bandwidth = width / mid
    return {"mid": mid, "upper": upper, "lower": lower, "pct_b": pct_b, "bandwidth": bandwidth}


def keltner(
    high: Any, low: Any, close: Any, n: int = 20, atr_n: int = 10, mult: float = 2.0
) -> dict[str, Arr]:
    mid = ema(close, n)
    a = atr(high, low, close, atr_n)
    return {"mid": mid, "upper": mid + mult * a, "lower": mid - mult * a}


def donchian(high: Any, low: Any, n: int = 20) -> dict[str, Arr]:
    """Highest high / lowest low of the PREVIOUS n bars (current bar excluded)."""
    hh = np.full(len(high), np.nan)
    ll = np.full(len(low), np.nan)
    hh[1:] = k.rolling_max(_f(high), n)[:-1]
    ll[1:] = k.rolling_min(_f(low), n)[:-1]
    return {"upper": hh, "lower": ll, "mid": (hh + ll) / 2}


def realized_vol(close: Any, n: int = 20, bars_per_year: float = 252.0) -> Arr:
    """Annualised standard deviation of log returns (sample, ddof=1). Bars per year depend on the asset:
    FX/CFD daily ≈ 260, stocks 252, crypto daily 365; multiply by bars per day for intraday."""
    c = _f(close)
    r = np.full(c.shape[0], np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        r[1:] = np.log(c[1:] / c[:-1])
    sd = k.rolling_std(r, n, 1)
    return sd * math.sqrt(bars_per_year)


def percent_rank(x: Any, n: int = 252) -> Arr:
    return k.percent_rank(_f(x), n)


# ---------------------------------------------------------------- trend


def dmi(high: Any, low: Any, close: Any, n: int = 14, adx_smoothing: int = 14) -> dict[str, Arr]:
    """+DI, −DI and ADX with Wilder smoothing (TradingView ``ta.dmi``)."""
    h, lo = _f(high), _f(low)
    up = change(h)
    down = -change(lo)
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    plus_dm[0] = minus_dm[0] = np.nan
    tr = true_range(h, lo, close)
    tr[0] = np.nan
    tr_s = rma(tr, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        plus = 100.0 * rma(plus_dm, n) / tr_s
        minus = 100.0 * rma(minus_dm, n) / tr_s
        total = plus + minus
        dx = 100.0 * np.abs(plus - minus) / np.where(total == 0, 1.0, total)
    return {"plus_di": plus, "minus_di": minus, "adx": rma(dx, adx_smoothing)}


def psar(high: Any, low: Any, close: Any, start: float = 0.02, inc: float = 0.02, max_af: float = 0.2) -> Arr:
    return k.psar(_f(high), _f(low), _f(close), start, inc, max_af)


def ichimoku(
    high: Any, low: Any, close: Any, tenkan: int = 9, kijun: int = 26, senkou_b: int = 52
) -> dict[str, Arr]:
    """Values KNOWN at each bar's close. On a chart, span A/B are drawn ``kijun`` bars ahead and the lagging
    span (close) ``kijun`` bars back; for signals compare price with ``span_a_now``/``span_b_now`` (the cloud
    plotted under the current bar), which were computed ``kijun`` bars ago."""
    h, lo = _f(high), _f(low)

    def mid(n: int) -> Arr:
        return (k.rolling_max(h, n) + k.rolling_min(lo, n)) / 2

    t, kj = mid(tenkan), mid(kijun)
    span_a = (t + kj) / 2
    span_b = mid(senkou_b)
    shift = kijun - 1  # TradingView offset: plotted kijun-1 bars after the bar that computed it

    def lag(x: Arr) -> Arr:
        out = np.full(x.shape[0], np.nan)
        out[shift:] = x[: x.shape[0] - shift]
        return out

    return {
        "tenkan": t,
        "kijun": kj,
        "span_a": span_a,
        "span_b": span_b,
        "span_a_now": lag(span_a),
        "span_b_now": lag(span_b),
    }


# ---------------------------------------------------------------- volume


def obv(close: Any, volume: Any) -> Arr:
    c, v = _f(close), _f(volume)
    d = np.sign(change(c))
    d[0] = 0.0
    return np.cumsum(d * v)


def vwap(high: Any, low: Any, close: Any, volume: Any, session: Ints) -> Arr:
    """Σ(typical price × volume) / Σ volume, restarting whenever ``session`` changes (e.g. the day number).
    Anchored VWAP: pass a session array that changes only at the anchor bar."""
    tp = (_f(high) + _f(low) + _f(close)) / 3
    return k.session_vwap(tp, _f(volume), np.ascontiguousarray(session, dtype=np.int64))


def anchored_vwap(high: Any, low: Any, close: Any, volume: Any, anchor_index: int) -> Arr:
    n = len(close)
    session = np.zeros(n, dtype=np.int64)
    session[anchor_index:] = 1
    out = vwap(high, low, close, volume, session)
    out[:anchor_index] = np.nan
    return out


# ---------------------------------------------------------------- levels

PivotMethod = Literal["standard", "fibonacci", "camarilla", "woodie", "demark"]


def pivot_levels(h: Any, lo: Any, c: Any, o: Any = None, method: PivotMethod = "standard") -> dict[str, Arr]:
    """Pivot levels from the PRIOR period's high/low/close (and open, for DeMark)."""
    h, lo, c = _f(h), _f(lo), _f(c)
    r = h - lo
    if method == "demark":
        op = _f(o)
        x = np.where(c < op, h + 2 * lo + c, np.where(c > op, 2 * h + lo + c, h + lo + 2 * c))
        return {"p": x / 4, "r1": x / 2 - lo, "s1": x / 2 - h}
    if method == "woodie":
        p = (h + lo + 2 * c) / 4
        return {"p": p, "r1": 2 * p - lo, "s1": 2 * p - h, "r2": p + r, "s2": p - r}
    if method == "camarilla":
        out = {"p": (h + lo + c) / 3}
        for i, f in enumerate((1.1 / 12, 1.1 / 6, 1.1 / 4, 1.1 / 2), start=1):
            out[f"r{i}"] = c + r * f
            out[f"s{i}"] = c - r * f
        return out
    p = (h + lo + c) / 3
    if method == "fibonacci":
        return {
            "p": p,
            "r1": p + 0.382 * r,
            "s1": p - 0.382 * r,
            "r2": p + 0.618 * r,
            "s2": p - 0.618 * r,
            "r3": p + r,
            "s3": p - r,
        }
    return {
        "p": p,
        "r1": 2 * p - lo,
        "s1": 2 * p - h,
        "r2": p + r,
        "s2": p - r,
        "r3": h + 2 * (p - lo),
        "s3": lo - 2 * (h - p),
    }


FIB_RETRACEMENTS = (0.236, 0.382, 0.5, 0.618, 0.786)
FIB_EXTENSIONS = (1.272, 1.618)


def fib_levels(swing_low: float, swing_high: float, *, up: bool = True) -> dict[str, float]:
    """Retracements and extensions of a CONFIRMED swing. ``up`` = the move went from the low to the high
    (levels measured down from the high); otherwise from the high to the low."""
    rng = swing_high - swing_low
    out: dict[str, float] = {}
    for f in FIB_RETRACEMENTS:
        out[f"ret_{f * 100:g}"] = swing_high - f * rng if up else swing_low + f * rng
    for f in FIB_EXTENSIONS:
        out[f"ext_{f * 100:g}"] = swing_low + f * rng if up else swing_high - f * rng
    return out


def fractal_swings(high: Any, low: Any, n: int = 2) -> dict[str, Arr]:
    """Bill Williams fractals: bar i is a swing high if its high is strictly above the n bars on each side.
    The swing is only KNOWN n bars later, so values are placed at bar i+n (``swing_high`` holds the price,
    ``swing_high_bar`` the index of the pivot bar). Never use them before they are confirmed."""
    h, lo = _f(high), _f(low)
    size = h.shape[0]
    sh = np.full(size, np.nan)
    sl = np.full(size, np.nan)
    shi = np.full(size, np.nan)
    sli = np.full(size, np.nan)
    for i in range(n, size - n):
        left_h, right_h = h[i - n : i], h[i + 1 : i + n + 1]
        if np.all(h[i] > left_h) and np.all(h[i] > right_h):
            sh[i + n], shi[i + n] = h[i], i
        left_l, right_l = lo[i - n : i], lo[i + 1 : i + n + 1]
        if np.all(lo[i] < left_l) and np.all(lo[i] < right_l):
            sl[i + n], sli[i + n] = lo[i], i
    return {"swing_high": sh, "swing_low": sl, "swing_high_bar": shi, "swing_low_bar": sli}
