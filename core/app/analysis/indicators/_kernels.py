"""Low-level loops. Compiled with numba when it is installed (``pip install -e core[fast]``), otherwise
plain Python (same results, slower). All inputs are float64 arrays; NaN marks "no value yet"."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

import numpy as np

try:
    from numba import njit as _njit

    def jit[F: Callable[..., Any]](fn: F) -> F:
        return cast(F, _njit(cache=True, nogil=True)(fn))

    HAVE_NUMBA = True
except ImportError:  # pragma: no cover - exercised on machines without numba

    def jit[F: Callable[..., Any]](fn: F) -> F:
        return fn

    HAVE_NUMBA = False

Arr = np.ndarray[Any, np.dtype[np.float64]]


@jit
def sma(x: Arr, n: int) -> Arr:
    """Simple moving average; NaN until n valid values (a NaN inside the window gives NaN)."""
    out = np.full(x.shape[0], np.nan)
    s = 0.0
    count = 0
    for i in range(x.shape[0]):
        v = x[i]
        if np.isnan(v):
            s = 0.0
            count = 0
            continue
        s += v
        count += 1
        if count > n:
            s -= x[i - n]
        if count >= n:
            out[i] = s / n
    return out


@jit
def ema_seeded(x: Arr, n: int, alpha: float) -> Arr:
    """Exponential smoothing seeded with the SMA of the first n valid values (TradingView/TA-Lib style).
    alpha = 2/(n+1) gives the EMA; alpha = 1/n gives Wilder's smoothing (RMA)."""
    out = np.full(x.shape[0], np.nan)
    start = 0
    while start < x.shape[0] and np.isnan(x[start]):
        start += 1
    if x.shape[0] - start < n:
        return out
    s = 0.0
    for i in range(start, start + n):
        s += x[i]
    prev = s / n
    out[start + n - 1] = prev
    for i in range(start + n, x.shape[0]):
        v = x[i]
        if np.isnan(v):
            out[i] = prev
            continue
        prev = alpha * v + (1.0 - alpha) * prev
        out[i] = prev
    return out


@jit
def rolling_max(x: Arr, n: int) -> Arr:
    out = np.full(x.shape[0], np.nan)
    for i in range(n - 1, x.shape[0]):
        m = x[i]
        for j in range(i - n + 1, i):
            if x[j] > m:
                m = x[j]
        out[i] = m
    return out


@jit
def rolling_min(x: Arr, n: int) -> Arr:
    out = np.full(x.shape[0], np.nan)
    for i in range(n - 1, x.shape[0]):
        m = x[i]
        for j in range(i - n + 1, i):
            if x[j] < m:
                m = x[j]
        out[i] = m
    return out


@jit
def rolling_std(x: Arr, n: int, ddof: int) -> Arr:
    out = np.full(x.shape[0], np.nan)
    for i in range(n - 1, x.shape[0]):
        m = 0.0
        for j in range(i - n + 1, i + 1):
            m += x[j]
        m /= n
        v = 0.0
        for j in range(i - n + 1, i + 1):
            v += (x[j] - m) ** 2
        out[i] = np.sqrt(v / (n - ddof))
    return out


@jit
def true_range(high: Arr, low: Arr, close: Arr) -> Arr:
    out = np.empty(high.shape[0])
    for i in range(high.shape[0]):
        hl = high[i] - low[i]
        if i == 0:
            out[i] = hl
        else:
            out[i] = max(hl, abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1]))
    return out


@jit
def psar(high: Arr, low: Arr, close: Arr, start: float, inc: float, max_af: float) -> Arr:
    """Wilder's Parabolic SAR, written like TradingView's reference ``ta.sar`` (first trend from the first
    two closes). The SAR may not enter the prior two bars' range."""
    n = high.shape[0]
    out = np.full(n, np.nan)
    if n < 2:
        return out
    below = close[1] > close[0]  # SAR below price = uptrend
    ext = high[1] if below else low[1]
    result = low[0] if below else high[0]
    af = start
    for i in range(1, n):
        first = i == 1
        result = result + af * (ext - result)
        if below:
            if result > low[i]:
                first = True
                below = False
                result = max(high[i], ext)
                ext = low[i]
                af = start
        elif result < high[i]:
            first = True
            below = True
            result = min(low[i], ext)
            ext = high[i]
            af = start
        if not first:
            if below:
                if high[i] > ext:
                    ext = high[i]
                    af = min(af + inc, max_af)
            elif low[i] < ext:
                ext = low[i]
                af = min(af + inc, max_af)
        if below:
            result = min(result, low[i - 1])
            if i > 1:
                result = min(result, low[i - 2])
        else:
            result = max(result, high[i - 1])
            if i > 1:
                result = max(result, high[i - 2])
        out[i] = result
    return out


@jit
def percent_rank(x: Arr, n: int) -> Arr:
    """Percent of the previous n values that are <= the current value (TradingView ``ta.percentrank``)."""
    out = np.full(x.shape[0], np.nan)
    for i in range(n, x.shape[0]):
        if np.isnan(x[i]):
            continue
        c = 0
        valid = True
        for j in range(i - n, i):
            if np.isnan(x[j]):
                valid = False
                break
            if x[j] <= x[i]:
                c += 1
        if valid:
            out[i] = 100.0 * c / n
    return out


@jit
def session_vwap(price: Arr, volume: Arr, session: np.ndarray[Any, np.dtype[np.int64]]) -> Arr:
    out = np.full(price.shape[0], np.nan)
    pv = 0.0
    vv = 0.0
    for i in range(price.shape[0]):
        if i == 0 or session[i] != session[i - 1]:
            pv = 0.0
            vv = 0.0
        pv += price[i] * volume[i]
        vv += volume[i]
        if vv > 0:
            out[i] = pv / vv
    return out
