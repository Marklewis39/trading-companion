"""Expected price ranges (T27): "80% range for the next N bars", by adaptive conformal inference.

Gibbs & Candès (2021): the score of a past forecast is how many forecast sigmas the price actually moved
(|log return over h bars| / sigma_h). The range for the next h bars is today's sigma times a quantile of past
scores. The quantile level adapts: each miss nudges it wider, each hit narrower, so long-run coverage stays at
the target even when the volatility model is biased or the market changes. Outcomes count only once they are
known (h bars later), so every coverage figure here is out of sample.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from app.predict.volatility import VolForecast, forecast

Arr = np.ndarray[Any, np.dtype[np.float64]]
GAMMA = 0.005  # step of the adaptive level (Gibbs & Candès use 0.005)
WINDOW = 500  # past scores the quantile is taken over
BURN_IN = 60  # scores needed before the first range


@dataclass
class PriceRange:
    horizon: int
    level: float  # target coverage, e.g. 0.8
    low: float
    high: float
    last_close: float
    coverage: float | None  # realised out-of-sample coverage, all history
    recent_coverage: float | None  # last 250 resolved ranges
    n: int  # resolved ranges behind the coverage figures
    model: str
    digits: int = 5

    def to_dict(self) -> dict[str, Any]:
        return {"horizon": self.horizon, "level": self.level, "low": self.low, "high": self.high,
                "last_close": self.last_close, "coverage": self.coverage, "recent_coverage": self.recent_coverage,
                "n": self.n, "model": self.model}  # fmt: skip

    def text(self, digits: int | None = None) -> str:
        digits = self.digits if digits is None else digits
        cov = (
            f" (held {self.recent_coverage:.0%} of the time lately)"
            if self.recent_coverage is not None
            else ""
        )
        return (f"{self.level:.0%} range for the next {self.horizon} bars: {self.low:.{digits}f} to "
                f"{self.high:.{digits}f}{cov}")  # fmt: skip


def conformal_path(close: Arr, sigma_h: Arr, h: int, level: float = 0.8,
                   gamma: float = GAMMA) -> tuple[Arr, Arr]:  # fmt: skip
    """Per bar t: the multiplier q_t (range = close_t * exp(+-q_t * sigma_t)) and whether the range made at t
    covered the price h bars later (nan until known)."""
    c = np.asarray(close, float)
    s = np.asarray(sigma_h, float)
    n = c.size
    alpha_target = 1 - level
    alpha = alpha_target
    q = np.full(n, np.nan)
    hit = np.full(n, np.nan)
    scores: list[float] = []
    for t in range(n):
        # outcome of the range made h bars ago is known now
        k = t - h
        if k >= 0 and np.isfinite(s[k]) and s[k] > 0:
            score = abs(math.log(c[t] / c[k])) / s[k]
            if np.isfinite(q[k]):
                err = 1.0 if score > q[k] else 0.0
                hit[k] = 1.0 - err
                alpha = alpha + gamma * (alpha_target - err)
            scores.append(score)
        if len(scores) >= BURN_IN and np.isfinite(s[t]) and s[t] > 0:
            past = np.asarray(scores[-WINDOW:])
            lvl = 1 - alpha
            q[t] = (
                float(past.max() * 1.5) if lvl >= 1 else (0.0 if lvl <= 0 else float(np.quantile(past, lvl)))
            )
    return q, hit


def price_range(df: pd.DataFrame, horizon: int = 5, level: float = 0.8,
                vol: VolForecast | None = None) -> PriceRange:  # fmt: skip
    vol = vol or forecast(df, horizons=tuple(sorted({1, 5, 20, horizon})))
    m = vol.models[vol.model]
    if horizon not in m.paths:
        raise ValueError(f"no {horizon}-bar forecast")
    close = df["close"].to_numpy(float)
    sig = np.sqrt(np.maximum(m.paths[horizon], 0.0))
    q, hit = conformal_path(close, sig, horizon, level)
    done = hit[np.isfinite(hit)]
    qt, st, c = q[-1], sig[-1], float(close[-1])
    lo, hi = (
        (c * math.exp(-qt * st), c * math.exp(qt * st))
        if np.isfinite(qt) and np.isfinite(st)
        else (math.nan, math.nan)
    )
    return PriceRange(horizon=horizon, level=level, low=lo, high=hi, last_close=c,
                      coverage=float(done.mean()) if done.size else None,
                      recent_coverage=float(done[-250:].mean()) if done.size else None, n=int(done.size),
                      model=vol.model)  # fmt: skip
