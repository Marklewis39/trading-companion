"""Trend structure (spec 2, 3, 7, 13, 14).

- ``labels``: each confirmed swing compared with the previous one of its type: HH/LH, HL/LL.
- ``swing_trend``: +1 while the latest high is HH and the latest low HL, -1 for LH + LL, else 0 (range).
- ``breaks``: BOS (close beyond the last swing in the trend's direction) and CHoCH (first close beyond the last swing
  against it). ``confirm="close"`` (default) or ``"wick"``.
- ``pullback_extreme``: the objective trend state from the course review (V3). An uptrend holds until a close below
  the lowest low of the latest pullback; a close above the prior high starts a new impulse. Also gives the phase of
  the current leg: run (impulse) or pullback.
- ``premium_discount``: where the close sits inside the current swing range (0 = swing low, 1 = swing high).
"""

from __future__ import annotations

from typing import Literal

import numpy as np

from app.analysis.features import Detection, fmt

from .base import Arr, Bars

Confirm = Literal["close", "wick"]


def labels(sw: list[Detection], digits: int = 5) -> list[Detection]:
    out = []
    last: dict[str, float] = {}
    for s in sw:
        prev = last.get(s.kind)
        last[s.kind] = s.price
        if prev is None or s.price == prev:
            continue
        if s.kind == "swing_high":
            kind, word = ("HH", "higher high") if s.price > prev else ("LH", "lower high")
        else:
            kind, word = ("HL", "higher low") if s.price > prev else ("LL", "lower low")
        out.append(Detection(kind, 1 if kind in ("HH", "HL") else -1, s.at, s.start, s.price,
                             f"A {word} at {fmt(s.price, digits)} (previous {fmt(prev, digits)})"))  # fmt: skip
    return out


def swing_trend(n: int, lab: list[Detection]) -> np.ndarray[tuple[int], np.dtype[np.int8]]:
    """Trend per bar from the latest high label and low label known at that bar."""
    out = np.zeros(n, dtype=np.int8)
    hi = lo = ""
    j = 0
    for t in range(n):
        while j < len(lab) and lab[j].at <= t:
            if lab[j].kind in ("HH", "LH"):
                hi = lab[j].kind
            else:
                lo = lab[j].kind
            j += 1
        out[t] = 1 if (hi, lo) == ("HH", "HL") else -1 if (hi, lo) == ("LH", "LL") else 0
    return out


def breaks(b: Bars, sw: list[Detection], confirm: Confirm = "close") -> list[Detection]:
    """BOS and CHoCH events, at most one per swing (a level counts once it has been broken)."""
    out: list[Detection] = []
    hi: Detection | None = None
    lo: Detection | None = None
    bias = 0
    j = 0
    up_px = b.c if confirm == "close" else b.h
    dn_px = b.c if confirm == "close" else b.l
    for t in range(len(b)):
        while j < len(sw) and sw[j].at <= t:
            if sw[j].kind == "swing_high":
                hi = sw[j]
            else:
                lo = sw[j]
            j += 1
        if hi is not None and hi.at < t and up_px[t] > hi.price:
            kind = "choch" if bias == -1 else "bos"
            what = ("first close above the last swing high in a downtrend: the trend may be turning up"
                    if kind == "choch" else "price closed above the last swing high: the up move continues")  # fmt: skip
            out.append(Detection(kind, 1, t, hi.start, hi.price, f"{fmt(hi.price, b.digits)} broken, {what}",
                                 meta={"swing_at": hi.at, "confirm": confirm}))  # fmt: skip
            bias, hi = 1, None
        if lo is not None and lo.at < t and dn_px[t] < lo.price:
            kind = "choch" if bias == 1 else "bos"
            what = ("first close below the last swing low in an uptrend: the trend may be turning down"
                    if kind == "choch" else "price closed below the last swing low: the down move continues")  # fmt: skip
            out.append(Detection(kind, -1, t, lo.start, lo.price, f"{fmt(lo.price, b.digits)} broken, {what}",
                                 meta={"swing_at": lo.at, "confirm": confirm}))  # fmt: skip
            bias, lo = -1, None
    return out


def pullback_extreme(
    b: Bars,
) -> tuple[np.ndarray[tuple[int], np.dtype[np.int8]], np.ndarray[tuple[int], np.dtype[np.int8]], Arr]:
    """Trend (+1/-1), phase (+1 run / -1 pullback) and the protected level, per bar.

    Uptrend: ``protected`` is the lowest low of the pullback before the latest breakout. A close above the impulse
    high is a new impulse (the pullback just finished becomes the new protected low); a close below ``protected``
    flips the trend down, and the mirror rules apply."""
    n = len(b)
    trend = np.zeros(n, dtype=np.int8)
    phase = np.zeros(n, dtype=np.int8)
    prot = np.full(n, np.nan)
    if n == 0:
        return trend, phase, prot
    state = 1 if n < 2 or b.c[1] >= b.c[0] else -1
    ext = float(b.h[0] if state == 1 else b.l[0])  # impulse extreme (high in an uptrend)
    protected = float(b.l[0] if state == 1 else b.h[0])
    pull = np.inf if state == 1 else -np.inf  # extreme of the current pullback
    ph = 1
    for t in range(n):
        h, lo, c = float(b.h[t]), float(b.l[t]), float(b.c[t])
        if state == 1:
            if c > ext:
                if np.isfinite(pull):
                    protected = pull
                ext, pull, ph = max(ext, h), np.inf, 1
            elif h > ext:
                ext, pull, ph = h, np.inf, 1
            else:
                pull, ph = min(pull, lo), -1
            if c < protected:
                state, protected, ext, pull, ph = -1, ext, lo, -np.inf, 1
        else:
            if c < ext:
                if np.isfinite(pull):
                    protected = pull
                ext, pull, ph = min(ext, lo), -np.inf, 1
            elif lo < ext:
                ext, pull, ph = lo, -np.inf, 1
            else:
                pull, ph = max(pull, h), -1
            if c > protected:
                state, protected, ext, pull, ph = 1, ext, h, np.inf, 1
        trend[t], phase[t], prot[t] = state, ph, protected
    return trend, phase, prot


def premium_discount(b: Bars, sw: list[Detection]) -> Arr:
    """0..1 position of the close inside the range between the latest confirmed swing low and high (NaN until both
    exist; can go below 0 or above 1 when price leaves the range). Above 0.5 = premium, below = discount."""
    n = len(b)
    out = np.full(n, np.nan)
    hi = lo = np.nan
    j = 0
    for t in range(n):
        while j < len(sw) and sw[j].at <= t:
            if sw[j].kind == "swing_high":
                hi = sw[j].price
            else:
                lo = sw[j].price
            j += 1
        if np.isfinite(hi) and np.isfinite(lo) and hi > lo:
            out[t] = (b.c[t] - lo) / (hi - lo)
    return out
