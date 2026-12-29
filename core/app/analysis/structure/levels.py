"""Support and resistance zones (spec 8, 24) as seen at the close of one bar ``t``.

Zones are a snapshot: ``sr_zones(b, sw, t)`` uses only bars up to ``t`` (non-repainting by construction).

- Swing clusters: confirmed swing prices grouped when they are within ``width_atr`` x ATR of each other. Strength =
  sum of recency weights (half-life ``half_life`` bars) x a bonus when a round number sits inside. ``touches`` =
  number of swings in the cluster.
- Prior day and prior week high/low (day boundary at the New York close, as charting platforms use for FX).
- Round numbers: FX every 50 pips (1.0850, 1.0900; 0.50 on JPY pairs), gold every $10 (minor) and $50 (major),
  other markets by price size.
- Angular level: the line through the closes of the last two swing lows (rising) or highs (falling).
"""

from __future__ import annotations

import math

import numpy as np

from app.analysis.features import Detection, Zone, fmt
from app.analysis.indicators import period_keys

from .base import Bars


def round_steps(price: float, asset_class: str | None = None, digits: int = 5) -> tuple[float, float]:
    """(minor, major) round-number spacing for a market."""
    if asset_class == "fx" or (asset_class is None and price < 500 and digits in (3, 5)):
        pip = 0.01 if digits <= 3 else 0.0001
        return 50 * pip, 100 * pip
    if asset_class == "metal" and price > 500:
        return 10.0, 50.0
    mag = 10 ** math.floor(math.log10(price)) if price > 0 else 1.0
    return mag / 10, mag / 2


def round_levels(price: float, span: float, step: float) -> list[float]:
    if step <= 0:
        return []
    lo, hi = math.floor((price - span) / step), math.ceil((price + span) / step)
    return [round(k * step, 10) for k in range(lo, hi + 1)]


def prior_period_levels(b: Bars, t: int, period: str) -> tuple[float, float] | None:
    """High and low of the period (day/week) before the one bar ``t`` is in."""
    if b.ts is None or t < 1:
        return None
    if period not in b.period_starts:
        b.period_starts[period] = period_keys(b.ts, period, "ny_close").to_numpy()  # type: ignore[arg-type]
    keys = b.period_starts[period][: t + 1]
    prev = np.flatnonzero(keys < keys[t])
    if prev.size == 0:
        return None
    last = keys[prev[-1]]
    m = keys == last
    return float(np.max(b.h[: t + 1][m])), float(np.min(b.l[: t + 1][m]))


def sr_zones(b: Bars, sw: list[Detection], t: int, *, lookback: int = 500, width_atr: float = 0.35,
             half_life: float = 150.0, asset_class: str | None = None, max_zones: int = 8) -> list[Zone]:  # fmt: skip
    """The strongest support/resistance zones around the close of bar ``t``, nearest first within each side."""
    if t < 0 or t >= len(b):
        return []
    a = b.atr_at(t)
    close = float(b.c[t])
    width = width_atr * a
    pts = sorted((s for s in sw if s.at <= t and s.start >= t - lookback), key=lambda s: s.price)
    minor, major = round_steps(close, asset_class, b.digits)
    clusters: list[list[Detection]] = []
    for s in pts:
        if clusters and s.price - clusters[-1][0].price <= width:
            clusters[-1].append(s)
        else:
            clusters.append([s])
    zones: list[Zone] = []
    for cl in clusters:
        lo, hi = min(s.price for s in cl), max(s.price for s in cl)
        if hi - lo < width:
            pad = (width - (hi - lo)) / 2
            lo, hi = lo - pad, hi + pad
        weight = sum(0.5 ** ((t - s.at) / half_life) for s in cl)
        rounds = [r for r in round_levels((lo + hi) / 2, hi - lo, minor) if lo <= r <= hi]
        if rounds:
            weight *= 1.5 if any(abs(r / major - round(r / major)) < 1e-9 for r in rounds) else 1.2
        side = "support" if hi < close else "resistance" if lo > close else "pivot"
        what = {"support": "Support", "resistance": "Resistance", "pivot": "Price is inside a level"}[side]
        n = len(cl)
        zones.append(Zone(side, lo, hi, round(weight, 3), n,
                          f"{what} {fmt(lo, b.digits)}-{fmt(hi, b.digits)}: price turned here {n} time{'s' if n > 1 else ''}"
                          + (f", round number {fmt(rounds[0], b.digits)}" if rounds else "")))  # fmt: skip
    for period, word in (("day", "yesterday's"), ("week", "last week's")):
        lv = prior_period_levels(b, t, period)
        if lv is None:
            continue
        for px, which in ((lv[0], "high"), (lv[1], "low")):
            zones.append(Zone(f"prior_{period}_{which}", px - width / 4, px + width / 4, 1.0, 0,
                              f"{word.capitalize()} {which} {fmt(px, b.digits)}"))  # fmt: skip
    for r in round_levels(close, 3 * a, major):
        zones.append(Zone("round", r - width / 4, r + width / 4, 0.5, 0, f"Round number {fmt(r, b.digits)}"))
    near = sorted(zones, key=lambda z: (-z.strength, abs(z.mid - close)))[:max_zones]
    return sorted(near, key=lambda z: abs(z.mid - close))


def touch_count(b: Bars, zone: Zone, t: int, lookback: int = 500) -> int:
    """Bars (up to ``t``) whose range entered the zone but closed outside it: price tested the level and left."""
    s = slice(max(0, t - lookback), t + 1)
    entered = (b.l[s] <= zone.top) & (b.h[s] >= zone.bottom)
    outside = (b.c[s] > zone.top) | (b.c[s] < zone.bottom)
    return int(np.count_nonzero(entered & outside))


def angular_level(b: Bars, sw: list[Detection], t: int) -> tuple[str, float] | None:
    """Trendline through the closes of the last two swing lows if they rise (support), else the last two swing highs
    if they fall (resistance); its value at bar ``t``."""
    for kind, rising in (("swing_low", True), ("swing_high", False)):
        pts = [s for s in sw if s.kind == kind and s.at <= t][-2:]
        if len(pts) < 2:
            continue
        (i1, c1), (i2, c2) = ((s.start, float(b.c[s.start])) for s in pts)
        if i2 == i1 or (c2 > c1) != rising:
            continue
        slope = (c2 - c1) / (i2 - i1)
        return ("support" if rising else "resistance"), c2 + slope * (t - i2)
    return None
