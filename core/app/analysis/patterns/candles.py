"""Candlestick patterns (spec 9, 20-22), defined relative to ATR(14) so they mean the same on every market.

Each detection is known at the close of its last candle and carries ``meta['context']``: where it happened
("at support", "at resistance", "after a rise", "after a fall" or "mid-range"). A candle pattern on its own is weak
evidence; the context is what makes it worth a look.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from app.analysis.features import EVIDENCE, Detection, fmt
from app.analysis.structure.base import Bars

Mask = np.ndarray[Any, np.dtype[np.bool_]]


def _shift(x: np.ndarray[Any, Any], k: int, fill: float = np.nan) -> np.ndarray[Any, Any]:
    out = np.full(x.shape[0], fill, dtype=np.float64)
    if k < x.shape[0]:
        out[k:] = x[: x.shape[0] - k]
    return out


def context(b: Bars, sw: list[Detection], i: int, lookback: int = 10) -> str:
    """Where bar ``i`` sits: near a swing level known before it, else the direction of the last ``lookback`` bars."""
    a = b.atr_at(i)
    near = 0.5 * a
    for s in reversed(sw):
        if s.at >= i:
            continue
        if s.kind == "swing_low" and abs(b.l[i] - s.price) <= near:
            return "at support"
        if s.kind == "swing_high" and abs(b.h[i] - s.price) <= near:
            return "at resistance"
        if s.at < i - 300:
            break
    if i >= lookback:
        move = b.c[i - 1] - b.c[i - lookback]
        if move > 1.5 * a:
            return "after a rise"
        if move < -1.5 * a:
            return "after a fall"
    return "mid-range"


def candles(b: Bars, sw: list[Detection]) -> list[Detection]:
    o, h, lo, c = b.o, b.h, b.l, b.c
    a = np.where(np.isfinite(b.atr), b.atr, np.nan)
    rng = h - lo
    body = np.abs(c - o)
    top, bot = np.maximum(o, c), np.minimum(o, c)
    upper, lower = h - top, bot - lo
    up, down = c > o, c < o
    o1, h1, l1, c1 = _shift(o, 1), _shift(h, 1), _shift(lo, 1), _shift(c, 1)
    body1 = np.abs(c1 - o1)
    up1, down1 = c1 > o1, c1 < o1
    o2, c2 = _shift(o, 2), _shift(c, 2)
    body2 = np.abs(c2 - o2)
    with np.errstate(invalid="ignore"):
        big = body >= 0.5 * a
        found: dict[str, tuple[Mask, Mask]] = {}  # kind -> (bullish mask, bearish mask)
        found["engulfing"] = (
            up & down1 & (o <= c1) & (c >= o1) & (body > body1),
            down & up1 & (o >= c1) & (c <= o1) & (body > body1),
        )
        found["engulfing_fx"] = (up & down1 & (body > body1), down & up1 & (body > body1))
        pin = (rng >= 0.5 * a) & (rng > 0)
        found["pin_bar"] = (
            pin & (lower >= 2 * body) & (bot >= lo + 2 * rng / 3),
            pin & (upper >= 2 * body) & (top <= lo + rng / 3),
        )
        found["candle_382"] = (pin & (bot >= h - 0.382 * rng), pin & (top <= lo + 0.382 * rng))
        doji = (rng > 0) & (body <= 0.1 * rng)
        found["doji"] = (doji, np.zeros_like(doji))
        inside = (h < h1) & (lo > l1)
        found["inside_bar"] = (inside, np.zeros_like(inside))
        big1 = body1 >= 0.5 * a
        found["harami"] = (
            big1 & down1 & up & (top < np.maximum(o1, c1)) & (bot > np.minimum(o1, c1)),
            big1 & up1 & down & (top < np.maximum(o1, c1)) & (bot > np.minimum(o1, c1)),
        )
        star_mid = (o2 + c2) / 2
        small1 = body1 <= 0.3 * body2
        big2 = body2 >= 0.5 * a
        found["morning_star"] = (big2 & (c2 < o2) & small1 & up & (c > star_mid), np.zeros_like(up))
        found["evening_star"] = (np.zeros_like(up), big2 & (c2 > o2) & small1 & down & (c < star_mid))
        b1, b2 = _shift(big.astype(float), 1, 0) > 0, _shift(big.astype(float), 2, 0) > 0
        u1, u2 = _shift(up.astype(float), 1, 0) > 0, _shift(up.astype(float), 2, 0) > 0
        d1, d2 = _shift(down.astype(float), 1, 0) > 0, _shift(down.astype(float), 2, 0) > 0
        found["three_soldiers"] = (up & u1 & u2 & big & b1 & b2 & (c > c1) & (c1 > c2) & (upper <= 0.3 * body),
                                   np.zeros_like(up))  # fmt: skip
        found["three_crows"] = (np.zeros_like(up),
                                down & d1 & d2 & big & b1 & b2 & (c < c1) & (c1 < c2) & (lower <= 0.3 * body))  # fmt: skip
        maru = (body >= 0.9 * rng) & (rng >= a)
        found["marubozu"] = (maru & up, maru & down)
        found["close_beyond"] = (c > h1, c < l1)
    out: list[Detection] = []
    for kind, (bull, bear) in found.items():
        for d, mask in ((1, bull), (-1, bear)):
            for i in map(int, np.flatnonzero(np.nan_to_num(mask, nan=0).astype(bool))):
                if not np.isfinite(a[i]):
                    continue  # ATR warm-up: sizes not known yet
                ctx = context(b, sw, i)
                name = _name(kind, d, ctx)
                start = (
                    i - 2
                    if kind in ("morning_star", "evening_star", "three_soldiers", "three_crows")
                    else (
                        i - 1
                        if kind in ("engulfing", "engulfing_fx", "inside_bar", "harami", "close_beyond")
                        else i
                    )
                )
                if kind in ("doji", "inside_bar"):
                    d = 0
                word = {1: "buyers", -1: "sellers", 0: "indecision"}[d]
                out.append(Detection(kind, d, i, start, float(c[i]),
                                     f"{name} {ctx} at {fmt(float(c[i]), b.digits)} ({word})",
                                     meta={"context": ctx}))  # fmt: skip
    out.sort(key=lambda x: (x.at, x.kind))
    return out


def _name(kind: str, d: int, ctx: str) -> str:
    if kind == "pin_bar":
        if d > 0:
            return "Hammer" if ctx in ("after a fall", "at support") else "Bullish pin bar"
        return "Shooting star" if ctx in ("after a rise", "at resistance") else "Bearish pin bar"
    base = EVIDENCE[kind].name
    if kind in ("engulfing", "engulfing_fx", "harami", "marubozu", "candle_382"):
        return f"{'Bullish' if d > 0 else 'Bearish'} {base[0].lower()}{base[1:]}"
    if kind == "close_beyond":
        return "Close above the previous high" if d > 0 else "Close below the previous low"
    return base
