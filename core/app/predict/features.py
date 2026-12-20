"""Point-in-time features for the meta-label model (T27). Every value at bar t uses only bars closed by t, higher-
timeframe bars closed by then, and the news calendar's *schedule* (never a release's numbers before it is out).

The arrays are computed once per ``Features`` and cached on it; a row is a lookup. A test checks that features
built from history cut at t equal the full-history ones (no look-ahead).
"""

from __future__ import annotations

import math
import zlib
from typing import Any

import numpy as np
import pandas as pd

from app.analysis.regime.classifier import efficiency_ratio
from app.domain.symbols import canonical_symbol
from app.strategies import Signal
from app.strategies.context import Features

Arr = np.ndarray[Any, np.dtype[np.float64]]
FEATURES = (
    "side", "trend_votes", "range_votes", "adx", "efficiency", "atr_pct", "trend_align", "structure_align",
    "htf_align", "dist_high_atr", "dist_low_atr", "stop_atr", "target_r", "hour", "dow", "mins_to_event",
    "spread_ratio", "asset_class", "timeframe_min", "symbol_code",
)  # fmt: skip
# signs the model must respect: a wider spread than usual never makes a trade more likely to win
MONOTONIC = {"spread_ratio": -1}
ASSET_CODES = {"fx": 0, "metal": 1, "index": 2, "energy": 3, "crypto": 4, "stock": 5}
NO_EVENT_MIN = 7 * 24 * 60.0
_KEY = ("_t27_features",)


def _arrays(f: Features) -> dict[str, Arr]:
    hit = f._ind.get(_KEY)
    if hit is not None:
        out: dict[str, Arr] = hit
        return out
    b = f.bars
    c, h, lo = (np.asarray(x, float) for x in (b.c, b.h, b.l))
    atr = np.asarray(f.ind("atr", 14), float)
    rs = f.regime
    hi20 = pd.Series(h).rolling(20, min_periods=1).max().to_numpy()
    lo20 = pd.Series(lo).rolling(20, min_periods=1).min().to_numpy()
    safe = np.where(atr > 0, atr, np.nan)
    if "spread" in f.df:
        sp = f.df["spread"].to_numpy(float)
        med = pd.Series(sp).rolling(100, min_periods=10).median().to_numpy()
        ratio = np.where((med > 0) & np.isfinite(sp), sp / med, 1.0)
    else:
        ratio = np.ones(f.n)
    # top higher timeframe: close against its 50-bar average, using its bars closed by each bar's close
    htf = np.zeros(f.n)
    if f.higher:
        tf = max(f.higher, key=lambda k: k.seconds)
        idx = np.array([f.htf_index(tf, t) for t in range(f.n)])
        if (idx >= 0).any():
            hc = f.htf_close(tf)
            hs = pd.Series(hc).rolling(50, min_periods=20).mean().to_numpy()
            ok = idx >= 0
            htf[ok] = np.sign(np.nan_to_num(hc[idx[ok]] - hs[idx[ok]]))
    events = np.array(sorted(pd.Timestamp(e.time_utc).as_unit("ns").value for e in f.events
                             if e.impact.value == "high"), np.int64)  # fmt: skip
    close_ns = f.close_time.as_unit("ns").asi8
    mins = np.full(f.n, NO_EVENT_MIN)
    if events.size:
        j = np.searchsorted(events, close_ns, side="right")
        ok = j < events.size
        mins[ok] = np.minimum((events[j[ok]] - close_ns[ok]) / 6e10, NO_EVENT_MIN)
    out = {
        "trend_votes": np.asarray(rs.votes_trend, float), "range_votes": np.asarray(rs.votes_range, float),
        "adx": np.asarray(f.ind("dmi", 14, key="adx"), float), "efficiency": np.asarray(efficiency_ratio(c, 10), float),
        "atr_pct": np.asarray(rs.vol_pct, float), "direction": np.asarray(rs.direction, float),
        "structure": np.asarray(rs.structure, float), "htf": htf, "atr": atr,
        "dist_high_atr": (hi20 - c) / safe, "dist_low_atr": (c - lo20) / safe,
        "hour": f.close_time.hour.to_numpy(float), "dow": f.close_time.day_of_week.to_numpy(float),
        "mins_to_event": mins, "spread_ratio": ratio,
    }  # fmt: skip
    f._ind[_KEY] = out
    return out


def row(f: Features, t: int, s: Signal) -> list[float]:
    """The feature vector of signal ``s`` made at the close of bar t, in ``FEATURES`` order."""
    a = _arrays(f)
    side = float(s.direction)
    atr = a["atr"][t]
    dist = abs(s.entry - s.stop) if s.stop is not None else math.nan
    tgt = abs(s.targets[0] - s.entry) / dist if s.targets and dist and dist > 0 else 0.0
    vals = {
        "side": side, "trend_votes": a["trend_votes"][t], "range_votes": a["range_votes"][t], "adx": a["adx"][t],
        "efficiency": a["efficiency"][t], "atr_pct": a["atr_pct"][t], "trend_align": a["direction"][t] * side,
        "structure_align": a["structure"][t] * side, "htf_align": a["htf"][t] * side,
        "dist_high_atr": a["dist_high_atr"][t], "dist_low_atr": a["dist_low_atr"][t],
        "stop_atr": dist / atr if atr and atr > 0 else math.nan, "target_r": tgt, "hour": a["hour"][t],
        "dow": a["dow"][t], "mins_to_event": a["mins_to_event"][t], "spread_ratio": a["spread_ratio"][t],
        "asset_class": float(ASSET_CODES.get(f.asset_class or "", 9)),
        "timeframe_min": float(_tf_minutes(f.timeframe)),
        "symbol_code": float(zlib.crc32(canonical_symbol(f.symbol).encode()) % 997),
    }  # fmt: skip
    return [float(vals[k]) for k in FEATURES]


def _tf_minutes(tf: str) -> int:
    from app.domain import Timeframe

    return Timeframe(tf).seconds // 60
