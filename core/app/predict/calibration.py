"""Turning model scores into honest probabilities (T27), and measuring how honest they are.

- Isotonic regression with 1,000+ calibration samples; beta calibration (Kull et al. 2017) with 200-1,000;
  fewer: no model (the base rate is used instead).
- Calibrators are fitted on out-of-fold scores only.
- A bootstrap of the calibrator gives the 90% interval around each probability.
- Brier score, Brier skill score against the base rate, and reliability bands (5 points wide).
- Wilson score interval for plain win rates.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from statistics import NormalDist
from typing import Any

import numpy as np

Arr = np.ndarray[Any, np.dtype[np.float64]]
ISOTONIC_MIN = 1000
BETA_MIN = 200
_EPS = 1e-6


def method_for(n: int) -> str:
    return "isotonic" if n >= ISOTONIC_MIN else ("beta" if n >= BETA_MIN else "none")


@dataclass
class Calibrator:
    method: str  # isotonic | beta | none
    model: Any = None
    rate: float = 0.5  # used by "none"

    @classmethod
    def fit(cls, scores: Arr, y: Arr, method: str | None = None) -> Calibrator:
        s, t = np.asarray(scores, float), np.asarray(y, float)
        m = method or method_for(s.size)
        rate = float(t.mean()) if t.size else 0.5
        if m == "isotonic":
            from sklearn.isotonic import IsotonicRegression

            iso = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip", increasing=True)
            iso.fit(s, t)
            return cls("isotonic", iso, rate)
        if m == "beta" and len(set(t.tolist())) == 2:
            from sklearn.linear_model import LogisticRegression

            lr = LogisticRegression()
            lr.fit(_beta_x(s), t)
            if (
                lr.coef_[0][0] < 0 or lr.coef_[0][1] < 0
            ):  # keep it monotonic: fall back to the plain logistic form
                lr = LogisticRegression().fit(_logit(s)[:, None], t)
                return cls("logistic", lr, rate)
            return cls("beta", lr, rate)
        return cls("none", None, rate)

    def predict(self, scores: Arr | float) -> Arr:
        s = np.atleast_1d(np.asarray(scores, float))
        if self.method == "isotonic":
            return np.asarray(self.model.predict(s), float)
        if self.method == "beta":
            return np.asarray(self.model.predict_proba(_beta_x(s))[:, 1], float)
        if self.method == "logistic":
            return np.asarray(self.model.predict_proba(_logit(s)[:, None])[:, 1], float)
        return np.full(s.size, self.rate)


def _beta_x(s: Arr) -> Arr:
    s = np.clip(s, _EPS, 1 - _EPS)
    return np.column_stack([np.log(s), -np.log(1 - s)])


def _logit(s: Arr) -> Arr:
    s = np.clip(s, _EPS, 1 - _EPS)
    return np.asarray(np.log(s / (1 - s)), float)


@dataclass
class BootCalibrator:
    """The calibrator plus ``runs`` bootstrap refits: the point is their median, the interval their 5th-95th
    percentile."""

    main: Calibrator
    boots: list[Calibrator] = field(default_factory=list)

    @classmethod
    def fit(cls, scores: Arr, y: Arr, runs: int = 100, seed: int = 0) -> BootCalibrator:
        s, t = np.asarray(scores, float), np.asarray(y, float)
        main = Calibrator.fit(s, t)
        rng = np.random.default_rng(seed)
        boots = []
        if main.method != "none":
            for _ in range(runs):
                i = rng.integers(0, s.size, s.size)
                boots.append(Calibrator.fit(s[i], t[i], main.method if main.method != "logistic" else "beta"))
        return cls(main, boots)

    def predict(self, scores: Arr | float) -> tuple[Arr, Arr, Arr]:
        """(point, low, high). The point is the median of the refits (bagging): a single isotonic fit can jump at
        the edges where few scores sit, and an overconfident edge would inflate sizing."""
        p = self.main.predict(scores)
        if not self.boots:
            return p, p, p
        b = np.vstack([c.predict(scores) for c in self.boots])
        p = np.median(b, axis=0)
        lo, hi = np.percentile(b, 5, axis=0), np.percentile(b, 95, axis=0)
        return p, np.minimum(lo, p), np.maximum(hi, p)


# ------------------------------------------------------------------------------------------------ measures


def brier(p: Arr, y: Arr) -> float:
    p, y = np.asarray(p, float), np.asarray(y, float)
    return float(np.mean((p - y) ** 2)) if p.size else math.nan


def brier_skill(p: Arr, y: Arr, base: Arr | float) -> float:
    """1 - Brier(model) / Brier(base rate): above 0 = better than just quoting the base rate."""
    b = np.broadcast_to(np.asarray(base, float), np.asarray(y).shape)
    ref = brier(b, y)
    return 1 - brier(p, y) / ref if ref > 0 else math.nan


def reliability(p: Arr, y: Arr, width: float = 0.05) -> list[dict[str, float]]:
    """Per band of predicted probability: how many, the average prediction, and how often it actually won."""
    p, y = np.asarray(p, float), np.asarray(y, float)
    out = []
    edges = np.arange(0, 1 + width / 2, width)
    for lo, hi in itertools.pairwise(edges):
        m = (p >= lo) & ((p < hi) if hi < 1 else (p <= hi))
        if m.any():
            out.append({"low": float(lo), "high": float(hi), "n": int(m.sum()), "predicted": float(p[m].mean()),
                        "realised": float(y[m].mean())})  # fmt: skip
    return out


def reliability_ok(bands: list[dict[str, float]], min_n: int = 30, tol: float = 0.05) -> bool:
    """Every band with ``min_n``+ ideas within ``tol`` of what it predicted, or within 2 binomial standard errors
    where the band is too small for ``tol`` to be measurable (30 ideas have an SE of about 9 points)."""
    for b in bands:
        if b["n"] < min_n:
            continue
        se = math.sqrt(max(b["predicted"] * (1 - b["predicted"]), 1e-9) / b["n"])
        if abs(b["predicted"] - b["realised"]) > max(tol, 2 * se):
            return False
    return True


def wilson(wins: int, n: int, level: float = 0.90) -> tuple[float, float, float]:
    """Win rate with its Wilson score interval: (rate, low, high). n = 0 gives (0.5, 0, 1)."""
    if n <= 0:
        return 0.5, 0.0, 1.0
    z = NormalDist().inv_cdf(0.5 + level / 2)
    p = wins / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return p, max(0.0, mid - half), min(1.0, mid + half)
