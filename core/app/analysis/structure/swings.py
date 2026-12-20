"""Swing points (spec 1): fractal swings confirmed k bars later, and an ATR ZigZag.

A swing high at bar i is only knowable once the k bars after it have closed, so ``Detection.at = i + k`` and
``start = i``. Using the extreme's own time would be lookahead.
"""

from __future__ import annotations

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from app.analysis.features import Detection, fmt

from .base import Arr, Bars


def _pivots(x: Arr, k: int, high: bool) -> np.ndarray[tuple[int], np.dtype[np.intp]]:
    """Bars that are the extreme of [i-k, i+k]: strictly beyond the k bars before, at least equal to the k after
    (so a flat top counts once, at its first bar)."""
    n = x.shape[0]
    if n < 2 * k + 1 or k < 1:
        return np.empty(0, dtype=np.intp)
    w = sliding_window_view(x, k)  # w[j] = x[j : j+k]
    centre = x[k : n - k]
    left, right = w[: n - 2 * k], w[k + 1 : n - k + 1]
    if high:
        ok = (centre > left.max(axis=1)) & (centre >= right.max(axis=1))
    else:
        ok = (centre < left.min(axis=1)) & (centre <= right.min(axis=1))
    return np.nonzero(ok)[0] + k


def swings(b: Bars, k: int = 2) -> list[Detection]:
    """Confirmed swing highs and lows, sorted by the bar they became known."""
    out: list[Detection] = []
    for i in _pivots(b.h, k, True):
        p = float(b.h[i])
        out.append(Detection("swing_high", 0, int(i) + k, int(i), p, f"Swing high at {fmt(p, b.digits)}",
                             meta={"k": k}))  # fmt: skip
    for i in _pivots(b.l, k, False):
        p = float(b.l[i])
        out.append(Detection("swing_low", 0, int(i) + k, int(i), p, f"Swing low at {fmt(p, b.digits)}",
                             meta={"k": k}))  # fmt: skip
    out.sort(key=lambda d: (d.at, d.start, d.kind))
    return out


def zigzag(b: Bars, mult: float = 2.0) -> tuple[list[Detection], Detection | None]:
    """ATR ZigZag: a top is confirmed when price falls ``mult`` x ATR below it (and mirror).

    Returns the confirmed turning points and the current, still-moving extreme (``provisional``: it can change, so
    it is never part of the non-repainting output)."""
    n = len(b)
    out: list[Detection] = []
    direction = 0  # +1 looking for a top, -1 for a bottom, 0 not started
    hi, hi_i, lo, lo_i = -np.inf, -1, np.inf, -1
    for i in range(n):
        a = b.atr[i]
        if not np.isfinite(a):
            continue
        thr = mult * a
        if b.h[i] > hi:
            hi, hi_i = float(b.h[i]), i
        if b.l[i] < lo:
            lo, lo_i = float(b.l[i]), i
        if direction >= 0 and hi_i >= 0 and hi - b.l[i] >= thr and hi_i < i:
            out.append(
                Detection(
                    "zigzag_high",
                    0,
                    i,
                    hi_i,
                    hi,
                    f"Top at {fmt(hi, b.digits)} (price then fell {mult:g} x ATR)",
                )
            )
            direction, lo, lo_i = -1, float(b.l[i]), i
            hi, hi_i = float(b.h[i]), i
        elif direction <= 0 and lo_i >= 0 and b.h[i] - lo >= thr and lo_i < i:
            out.append(
                Detection(
                    "zigzag_low",
                    0,
                    i,
                    lo_i,
                    lo,
                    f"Bottom at {fmt(lo, b.digits)} (price then rose {mult:g} x ATR)",
                )
            )
            direction, hi, hi_i = 1, float(b.h[i]), i
            lo, lo_i = float(b.l[i]), i
    last: Detection | None = None
    if direction == 1 and hi_i >= 0:
        last = Detection(
            "zigzag_high", 0, n - 1, hi_i, hi, "Current high (not confirmed yet)", meta={"provisional": True}
        )
    elif direction == -1 and lo_i >= 0:
        last = Detection(
            "zigzag_low", 0, n - 1, lo_i, lo, "Current low (not confirmed yet)", meta={"provisional": True}
        )
    return out, last
