"""Statistics that guard against overfitting (T14).

- Probabilistic and Deflated Sharpe Ratio (Bailey & López de Prado, 2012/2014): how likely the true Sharpe is
  above a benchmark, given the sample length, skew and fat tails; deflated for the number of strategies tried.
- Minimum Track Record Length: how many observations a Sharpe needs before it is believable.
- Probability of Backtest Overfitting by combinatorially symmetric cross-validation (CSCV, Bailey et al. 2017):
  how often the configuration that looked best in-sample ranks below the median out-of-sample.
- Bootstrap bands for live monitoring: the drawdown and average result a strategy's own trades make likely.

Sharpe ratios here are per observation (daily) unless the name says ``annual``; ``ANNUAL`` days per year.
"""

from __future__ import annotations

import math
from itertools import combinations
from statistics import NormalDist
from typing import Any

import numpy as np

Arr = np.ndarray[Any, np.dtype[np.float64]]
ANNUAL = 252
EULER = 0.5772156649015329
_N = NormalDist()


def sharpe(r: Arr) -> float:
    """Per-observation Sharpe (mean over sample standard deviation); 0 when flat."""
    r = np.asarray(r, float)
    if r.size < 2:
        return 0.0
    sd = float(r.std(ddof=1))
    return float(r.mean()) / sd if sd > 0 else 0.0


def annual(sr: float, periods: int = ANNUAL) -> float:
    return sr * math.sqrt(periods)


def moments(r: Arr) -> tuple[float, float]:
    """Skew and (non-excess) kurtosis; a normal distribution gives (0, 3)."""
    r = np.asarray(r, float)
    if r.size < 3 or r.std() == 0:
        return 0.0, 3.0
    z = (r - r.mean()) / r.std()
    return float(np.mean(z**3)), float(np.mean(z**4))


def _se_term(sr: float, skew: float, kurt: float) -> float:
    return max(1 - skew * sr + (kurt - 1) / 4 * sr**2, 1e-12)


def psr(r: Arr, benchmark: float = 0.0) -> float:
    """Probability that the true per-observation Sharpe is above ``benchmark``."""
    r = np.asarray(r, float)
    t = r.size
    if t < 3:
        return 0.0
    sr = sharpe(r)
    skew, kurt = moments(r)
    return _N.cdf((sr - benchmark) * math.sqrt(t - 1) / math.sqrt(_se_term(sr, skew, kurt)))


def expected_max_sharpe(n_trials: int, trial_sharpe_var: float) -> float:
    """The best Sharpe you would expect from ``n_trials`` strategies with no skill (False Strategy Theorem)."""
    if n_trials < 2 or trial_sharpe_var <= 0:
        return 0.0
    sd = math.sqrt(trial_sharpe_var)
    return sd * ((1 - EULER) * _N.inv_cdf(1 - 1 / n_trials) + EULER * _N.inv_cdf(1 - 1 / (n_trials * math.e)))


def dsr(r: Arr, n_trials: int, trial_sharpe_var: float) -> tuple[float, float]:
    """Deflated Sharpe Ratio: PSR against the best Sharpe luck alone would give after ``n_trials`` tries.
    Returns (dsr, that benchmark Sharpe)."""
    bench = expected_max_sharpe(n_trials, trial_sharpe_var)
    return psr(r, bench), bench


def min_track_record(r: Arr, benchmark: float = 0.0, confidence: float = 0.95) -> float:
    """Observations needed for the observed Sharpe to beat ``benchmark`` with ``confidence``; inf if it cannot."""
    sr = sharpe(r)
    if sr <= benchmark:
        return math.inf
    skew, kurt = moments(r)
    z = _N.inv_cdf(confidence)
    return 1 + _se_term(sr, skew, kurt) * (z / (sr - benchmark)) ** 2


def pbo(returns: Arr, blocks: int = 16) -> tuple[float, Arr]:
    """Probability of Backtest Overfitting by CSCV.

    ``returns``: T x N matrix, one column per configuration tried, same dates. The rows are cut into ``blocks``
    groups; every half/half split is tried. For each, the configuration with the best in-sample Sharpe is ranked
    out-of-sample; PBO is the share of splits where it lands in the bottom half. Returns (pbo, logits)."""
    m = np.asarray(returns, float)
    t, n = m.shape
    if n < 2 or t < blocks * 4:
        return math.nan, np.zeros(0)
    blocks -= blocks % 2
    parts = np.array_split(np.arange(t), blocks)
    s1 = np.array([m[p].sum(0) for p in parts])  # blocks x N
    s2 = np.array([(m[p] ** 2).sum(0) for p in parts])
    cnt = np.array([len(p) for p in parts], float)
    combos = np.array(
        [[i in c for i in range(blocks)] for c in combinations(range(blocks), blocks // 2)], float
    )

    def sr(a1: Arr, a2: Arr, k: Arr) -> Arr:
        mean = a1 / k[:, None]
        var = (a2 - k[:, None] * mean**2) / np.maximum(k[:, None] - 1, 1)
        return np.where(var > 0, mean / np.sqrt(np.maximum(var, 1e-300)), 0.0)

    is_sr = sr(combos @ s1, combos @ s2, combos @ cnt)
    rest = 1 - combos
    oos_sr = sr(rest @ s1, rest @ s2, rest @ cnt)
    best = np.argmax(is_sr, axis=1)
    picked = oos_sr[np.arange(len(best)), best]
    rank = (oos_sr < picked[:, None]).sum(1) + 1  # 1 = worst out-of-sample
    w = rank / (n + 1)
    logits = np.log(w / (1 - w))
    return float(np.mean(logits <= 0)), logits


def bootstrap_bands(r: Arr, n: int, runs: int = 2000, seed: int = 0) -> dict[str, float]:
    """What ``n`` trades drawn from these R results usually look like: the 95th percentile of the largest
    drawdown (in R), the 5th percentile of the average result, and the 5-95% band of the total."""
    r = np.asarray(r, float)
    if r.size == 0 or n <= 0:
        return {"dd_p95": math.nan, "mean_p5": math.nan, "sum_p5": math.nan, "sum_p95": math.nan}
    rng = np.random.default_rng(seed)
    draws = rng.choice(r, size=(runs, n), replace=True)
    cum = np.cumsum(draws, axis=1)
    dd = (np.maximum.accumulate(np.maximum(cum, 0), axis=1) - cum).max(1)
    sums = cum[:, -1]
    return {"dd_p95": float(np.percentile(dd, 95)), "mean_p5": float(np.percentile(sums / n, 5)),
            "sum_p5": float(np.percentile(sums, 5)), "sum_p95": float(np.percentile(sums, 95))}  # fmt: skip


def drawdown_r(r: Arr) -> float:
    """Largest fall from a peak of the running total, in R (the start counts as a peak at 0)."""
    cum = np.cumsum(np.asarray(r, float))
    if cum.size == 0:
        return 0.0
    return float((np.maximum.accumulate(np.maximum(cum, 0)) - cum).max())


def welch_t(a: Arr, b: Arr) -> float:
    """Welch's t statistic for mean(a) - mean(b); 0 when either side is too small."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    if a.size < 2 or b.size < 2:
        return 0.0
    se = math.sqrt(a.var(ddof=1) / a.size + b.var(ddof=1) / b.size)
    return float((a.mean() - b.mean()) / se) if se > 0 else 0.0
