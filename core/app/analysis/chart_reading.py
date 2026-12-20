"""Everything T10 sees on a chart, in one call (batch) or one bar at a time (streaming).

``analyze(df)`` runs every detector over a bar frame (``app.data`` format) and returns an ``Analysis``: the
detections (each known at a bar close, see ``Detection.at``), per-bar trend arrays and the support/resistance zones
at the last bar. ``analysis.as_of(t)`` is what was known at the close of bar ``t``.

``ChartReader`` is the streaming version: ``update(bar)`` returns the detections that became known at that bar.
It re-runs the batch detectors over a rolling window, so its output equals the batch output over the same window
(tested); with a window shorter than the history, swings and ATR-based sizes near the window start can differ.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from app.analysis.features import Detection, Zone, fmt
from app.analysis.patterns import candles, converging, doubles, flags, head_shoulders, rsi_divergence, wyckoff
from app.analysis.structure import (
    Bars,
    angular_level,
    breaks,
    flip_zones,
    fvgs,
    inducement,
    labels,
    liquidity,
    order_blocks,
    premium_discount,
    pullback_extreme,
    sr_zones,
    swing_trend,
    swings,
    zigzag,
)

ZONE_KINDS = ("fvg", "order_block", "flip_zone")


@dataclass
class Settings:
    k_minor: int = 2  # fractal swings (inducement, candle context)
    k_internal: int = 5  # internal structure: BOS/CHoCH, patterns, zones
    zigzag_atr: float = 2.0
    confirm: str = "close"
    fvg_min_atr: float = 0.25
    ob_rules: frozenset[str] = frozenset({"a", "b", "d"})
    asset_class: str | None = None


@dataclass
class Analysis:
    bars: Bars
    detections: list[Detection]
    swing_trend: np.ndarray[Any, Any]
    trend: np.ndarray[Any, Any]  # pullback-extreme trend (+1/-1)
    phase: np.ndarray[Any, Any]  # +1 run (impulse), -1 pullback
    protected: np.ndarray[Any, Any]
    premium: np.ndarray[Any, Any]
    swing_list: list[Detection]
    settings: Settings = field(default_factory=Settings)

    def as_of(self, t: int) -> list[Detection]:
        return [d for d in (x.as_of(t) for x in self.detections) if d is not None]

    def of(self, *kinds: str) -> list[Detection]:
        return [d for d in self.detections if d.kind in kinds]

    def zones(self, t: int | None = None, max_zones: int = 8) -> list[Zone]:
        t = len(self.bars) - 1 if t is None else t
        return sr_zones(
            self.bars, self.swing_list, t, asset_class=self.settings.asset_class, max_zones=max_zones
        )

    def fresh_zones(self, t: int | None = None) -> list[Detection]:
        """FVGs, order blocks and flip zones not yet touched or broken at bar ``t``."""
        t = len(self.bars) - 1 if t is None else t
        return [d for d in self.detections if d.kind in ZONE_KINDS and d.fresh(t)]

    def summary(self, t: int | None = None, limit: int = 6) -> list[str]:
        """Plain-language lines about the chart at bar ``t``: trend, phase, the nearest levels, recent events."""
        b = self.bars
        t = len(b) - 1 if t is None else t
        if t < 0:
            return []
        lines: list[str] = []
        tr, ph = int(self.trend[t]), int(self.phase[t])
        lvl = self.protected[t]
        if np.isfinite(lvl):
            word = "Uptrend" if tr > 0 else "Downtrend"
            leg = "moving with the trend" if ph > 0 else "pulling back"
            lines.append(f"{word}, now {leg}. It holds while price stays {'above' if tr > 0 else 'below'} "
                         f"{fmt(float(lvl), b.digits)}")  # fmt: skip
        close = float(b.c[t])
        zs = self.zones(t)
        below = [z for z in zs if z.top < close and z.kind in ("support", "prior_day_low", "prior_week_low")]
        above = [
            z
            for z in zs
            if z.bottom > close and z.kind in ("resistance", "prior_day_high", "prior_week_high")
        ]
        if below:
            lines.append(below[0].text)
        if above:
            lines.append(above[0].text)
        recent = [d for d in self.as_of(t) if d.at > t - 20 and d.kind not in ("swing_high", "swing_low", "zigzag_high",
                  "zigzag_low", "close_beyond", "HH", "HL", "LH", "LL", "inside_bar", "doji")]  # fmt: skip
        for d in sorted(recent, key=lambda x: -x.at)[: max(0, limit - len(lines))]:
            lines.append(d.text)
        return lines[:limit]

    def overlay_zones(self, t: int | None = None, n: int = 4) -> list[dict[str, Any]]:
        """Boxes for the MT5 overlay: the nearest support/resistance plus fresh order blocks / gaps near price."""
        t = len(self.bars) - 1 if t is None else t
        close = float(self.bars.c[t])
        a = self.bars.atr_at(t)
        boxes = [z.overlay() for z in self.zones(t) if z.kind in ("support", "resistance")][:n]
        near = sorted((d for d in self.fresh_zones(t) if d.top is not None and d.bottom is not None
                       and min(abs(d.top - close), abs(d.bottom - close)) <= 3 * a),
                      key=lambda d: abs(d.price - close))  # fmt: skip
        for d in near[:2]:
            assert d.top is not None and d.bottom is not None
            boxes.append({"from": d.bottom, "to": d.top, "kind": d.text})
        return boxes

    def chart_objects(self, t: int | None = None) -> dict[str, list[dict[str, Any]]]:
        """Generic drawing format for the panel and extension: boxes (zones), lines (levels), labels (events)."""
        t = len(self.bars) - 1 if t is None else t
        boxes = [{"from": d.bottom, "to": d.top, "start": d.start, "kind": d.kind, "text": d.text}
                 for d in self.fresh_zones(t)]  # fmt: skip
        boxes += [
            {"from": z.bottom, "to": z.top, "start": None, "kind": z.kind, "text": z.text}
            for z in self.zones(t)
        ]
        lines = [{"price": d.price, "start": d.start, "end": d.at, "kind": d.kind, "text": d.text}
                 for d in self.as_of(t) if d.kind in ("bos", "choch", "liquidity")]  # fmt: skip
        ang = angular_level(self.bars, self.swing_list, t)
        if ang is not None:
            lines.append({"price": ang[1], "start": None, "end": t, "kind": f"trendline_{ang[0]}",
                          "text": f"Sloping {ang[0]} near {fmt(ang[1], self.bars.digits)}"})  # fmt: skip
        marks = [{"bar": d.at, "price": d.price, "kind": d.kind, "direction": d.direction, "text": d.text}
                 for d in self.as_of(t) if d.at > t - 50 and d.kind not in ("swing_high", "swing_low")]  # fmt: skip
        return {"boxes": boxes, "lines": lines, "labels": marks}


def analyze(df: pd.DataFrame | Bars, *, digits: int = 5, settings: Settings | None = None) -> Analysis:
    s = settings or Settings()
    b = df if isinstance(df, Bars) else Bars.from_frame(df, digits)
    sw = swings(b, s.k_internal)
    minor = swings(b, s.k_minor)
    zz, _ = zigzag(b, s.zigzag_atr)
    lab = labels(sw, b.digits)
    brk = breaks(b, sw, "wick" if s.confirm == "wick" else "close")
    gaps = fvgs(b, s.fvg_min_atr)
    obs = order_blocks(b, brk, gaps, sw, s.ob_rules)
    det: list[Detection] = [
        *sw, *zz, *lab, *brk, *gaps, *obs,
        *flip_zones(b, obs, sw), *inducement(b, obs, minor), *liquidity(b, sw),
        *candles(b, minor), *doubles(b, sw), *head_shoulders(b, sw), *converging(b, sw), *flags(b),
        *wyckoff(b), *rsi_divergence(b, sw),
    ]  # fmt: skip
    det.sort(key=lambda d: (d.at, d.kind, d.start, d.direction))
    trend, phase, prot = pullback_extreme(b)
    return Analysis(b, det, swing_trend(len(b), lab), trend, phase, prot, premium_discount(b, sw), sw, s)


class ChartReader:
    """Streaming wrapper: feed closed bars one at a time."""

    def __init__(self, window: int = 1500, digits: int = 5, settings: Settings | None = None) -> None:
        self.window = window
        self.digits = digits
        self.settings = settings or Settings()
        self.rows: deque[dict[str, Any]] = deque(maxlen=window)
        self.count = 0  # bars seen in total
        self.last: Analysis | None = None

    def update(self, bar: dict[str, Any]) -> list[Detection]:
        """Add one closed bar (keys open/high/low/close, optional tick_volume/ts_open); returns what became known
        at it. Bar indices in the returned detections are absolute (counted from the first bar fed)."""
        self.rows.append(bar)
        self.count += 1
        a = analyze(pd.DataFrame(list(self.rows)), digits=self.digits, settings=self.settings)
        self.last = a
        offset = self.count - len(self.rows)
        t = len(self.rows) - 1
        return [_shift(d, offset) for d in a.detections if d.at == t]


def _shift(d: Detection, k: int) -> Detection:
    if k == 0:
        return d
    from dataclasses import replace

    return replace(d, at=d.at + k, start=d.start + k,
                   touched_at=None if d.touched_at is None else d.touched_at + k,
                   broken_at=None if d.broken_at is None else d.broken_at + k)  # fmt: skip
