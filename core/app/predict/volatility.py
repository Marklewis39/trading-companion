"""Volatility forecasts (T27): how much price is likely to move, never which way.

Four models, chosen per market by out-of-sample QLIKE loss (the standard loss for variance forecasts; lower is
better):

- ``hist20``: average squared return of the last 20 bars (the baseline every model must beat);
- ``ewma``: RiskMetrics exponentially weighted variance, lambda 0.94;
- ``garch``: GARCH(1,1) fitted by maximum likelihood on the first 70% of the history;
- ``har``: HAR-RV (Corsi 2009): next variance from the last bar's, last week's and last month's range-based
  variance (Parkinson), one regression per horizon.

A model replaces the baseline only if its QLIKE on the last 30% is lower. Forecasts are in log-return units over
1, 5 and 20 bars (sigma of the sum of the next h returns).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from app.analysis.indicators._kernels import jit

Arr = np.ndarray[Any, np.dtype[np.float64]]
MODELS = ("hist20", "ewma", "garch", "har")
HORIZONS = (1, 5, 20)
LAMBDA = 0.94
TRAIN_SHARE = 0.7
_EPS = 1e-12


def log_returns(close: Arr) -> Arr:
    c = np.asarray(close, float)
    r = np.zeros_like(c)
    r[1:] = np.log(c[1:] / c[:-1])
    return r


def parkinson(df: pd.DataFrame) -> Arr:
    """Range-based variance per bar: (ln(high / low))^2 / (4 ln 2). Falls back to squared returns without ranges."""
    h, lo = df["high"].to_numpy(float), df["low"].to_numpy(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        p = np.log(h / lo) ** 2 / (4 * math.log(2))
    r2 = log_returns(df["close"].to_numpy(float)) ** 2
    return np.where(np.isfinite(p) & (p > 0), p, r2)


def qlike(realised: Arr, forecast: Arr) -> float:
    """QLIKE loss ln(f) + y/f, averaged (Patton 2011): robust to noisy realised variance, lower is better."""
    f = np.maximum(np.asarray(forecast, float), _EPS)
    y = np.asarray(realised, float)
    ok = np.isfinite(f) & np.isfinite(y)
    return float(np.mean(np.log(f[ok]) + y[ok] / f[ok])) if ok.any() else math.inf


# ------------------------------------------------------------------------------------------------ one-step paths


def _hist(r: Arr, n: int = 20) -> Arr:
    """Forecast for bar t+1 made at bar t (index t)."""
    s: Arr = pd.Series(r**2).rolling(n, min_periods=n).mean().to_numpy(float)
    return s


def _ewma(r: Arr, lam: float = LAMBDA) -> Arr:
    out = np.full(r.size, np.nan)
    if r.size < 21:
        return out
    s2 = float(np.mean(r[1:21] ** 2))
    for t in range(20, r.size):
        s2 = lam * s2 + (1 - lam) * r[t] ** 2
        out[t] = s2
    return out


def _garch_path(r: Arr, w: float, a: float, b: float) -> Arr:
    out = np.empty(r.size)
    s2 = float(np.var(r[1:])) if r.size > 2 else 1e-4
    for t in range(r.size):
        s2 = w + a * r[t] ** 2 + b * s2
        out[t] = s2
    return out


@jit
def _garch_nll(x: Arr, w: float, a: float, b: float, var: float) -> float:
    s2 = var
    tot = math.log(s2) + x[0] ** 2 / s2
    for t in range(1, x.shape[0]):
        s2 = w + a * x[t - 1] ** 2 + b * s2
        tot += math.log(s2) + x[t] ** 2 / s2
    return float(0.5 * tot)


def fit_garch(r: Arr) -> tuple[float, float, float]:
    """GARCH(1,1) by Gaussian maximum likelihood; falls back to EWMA-like values if the fit fails."""
    from scipy.optimize import minimize

    x = np.asarray(r[1:], float)
    x = x - x.mean()
    var = float(x.var()) or 1e-6

    def nll(p: Arr) -> float:
        w, a, b = p
        if w <= 0 or a < 0 or b < 0 or a + b >= 0.999:
            return 1e12
        return float(_garch_nll(x, float(w), float(a), float(b), var))

    best = None
    for a0, b0 in ((0.05, 0.9), (0.1, 0.85), (0.03, 0.95)):
        res = minimize(nll, np.array([var * (1 - a0 - b0), a0, b0]), method="Nelder-Mead",
                       options={"maxiter": 600, "xatol": 1e-10, "fatol": 1e-8})  # fmt: skip
        if (res.success or res.fun < 1e11) and (best is None or res.fun < best.fun):
            best = res
    if best is None:
        return var * 0.06, 0.06, 0.88
    w, a, b = (float(v) for v in best.x)
    return w, a, b


def _har_design(p: Arr) -> Arr:
    d = p
    wk = pd.Series(p).rolling(5, min_periods=5).mean().to_numpy()
    mo = pd.Series(p).rolling(22, min_periods=22).mean().to_numpy()
    return np.column_stack([np.ones(p.size), d, wk, mo])


def fit_har(p: Arr, r: Arr, h: int, end: int) -> Arr:
    """OLS coefficients for mean(r^2 over the next h bars) on [1, daily, weekly, monthly] range variance,
    using bars before ``end`` only."""
    x = _har_design(p)
    y = pd.Series(r**2).shift(-1).rolling(h, min_periods=h).mean().shift(-(h - 1)).to_numpy()
    ok = np.isfinite(x).all(1) & np.isfinite(y)
    ok[end - h :] = False
    if ok.sum() < 30:
        return np.array([float(np.nanmean(r**2)), 0.0, 0.0, 0.0])
    coef, *_ = np.linalg.lstsq(x[ok], y[ok], rcond=None)
    return np.asarray(coef, float)


# ------------------------------------------------------------------------------------------------ forecasts


@dataclass
class VolModel:
    """One fitted model: per-bar forecasts of the variance of the sum of the next h returns."""

    name: str
    paths: dict[int, Arr]  # h -> array over bars (forecast made at the close of bar t)

    def sigma(self, h: int, t: int = -1) -> float:
        v = self.paths[h][t]
        return math.sqrt(v) if np.isfinite(v) and v > 0 else math.nan


@dataclass
class VolForecast:
    model: str
    sigma: dict[int, float]  # log-return sd over the next h bars, from the last closed bar
    qlike: dict[str, float]
    baseline_qlike: float
    beats_baseline: bool
    n: int
    models: dict[str, VolModel] = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {"model": self.model, "sigma": {str(k): v for k, v in self.sigma.items()}, "qlike": self.qlike,
                "baseline_qlike": self.baseline_qlike, "beats_baseline": self.beats_baseline, "n": self.n}  # fmt: skip


def build_models(df: pd.DataFrame, horizons: tuple[int, ...] = HORIZONS) -> dict[str, VolModel]:
    r = log_returns(df["close"].to_numpy(float))
    p = parkinson(df)
    n = r.size
    end = max(int(n * TRAIN_SHARE), 60)
    out: dict[str, VolModel] = {}
    hist, ewma = _hist(r), _ewma(r)
    out["hist20"] = VolModel("hist20", {h: hist * h for h in horizons})
    out["ewma"] = VolModel("ewma", {h: ewma * h for h in horizons})
    if n >= 250:
        w, a, b = fit_garch(r[:end])
        one = _garch_path(r, w, a, b)
        pers = a + b
        long = w / (1 - pers) if pers < 1 else float(np.mean(r**2))
        paths = {}
        for h in horizons:
            k = np.arange(h)
            paths[h] = np.sum(long + np.power(pers, k)[None, :] * (one[:, None] - long), axis=1)
        out["garch"] = VolModel("garch", paths)
        x = _har_design(p)
        har = {}
        for h in horizons:
            coef = fit_har(p, r, h, end)
            har[h] = np.maximum(x @ coef, _EPS) * h
        out["har"] = VolModel("har", har)
    return out


def forecast(df: pd.DataFrame, horizons: tuple[int, ...] = HORIZONS) -> VolForecast:
    """Pick the model with the lowest out-of-sample QLIKE (one bar ahead); the 20-bar baseline unless beaten."""
    models = build_models(df, horizons)
    r = log_returns(df["close"].to_numpy(float))
    n = r.size
    start = max(int(n * TRAIN_SHARE), 60)
    y = np.append(r[1:] ** 2, np.nan)  # realised at t+1 for a forecast made at t
    scores = {}
    for name, m in models.items():
        f = m.paths[1][start : n - 1]
        scores[name] = qlike(y[start : n - 1], f) if f.size else math.inf
    base = scores["hist20"]
    best = min(scores, key=lambda k: scores[k])
    chosen = best if scores[best] < base else "hist20"
    m = models[chosen]
    return VolForecast(model=chosen, sigma={h: m.sigma(h) for h in horizons}, qlike=scores, baseline_qlike=base,
                       beats_baseline=chosen != "hist20", n=n, models=models)  # fmt: skip
