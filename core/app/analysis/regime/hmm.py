"""Small Gaussian hidden Markov model on returns, used as a high-volatility risk filter (T11 stretch).

Only **filtered** probabilities are used in the app: P(state at t | returns up to t). The smoothed probabilities
(``smooth``) use returns after t and exist only so a test can show they differ. Parameters are fitted on data before
each block (``filtered_walk_forward``), so no bar's probability depends on the future in any way.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

Arr = np.ndarray[Any, np.dtype[np.float64]]


@dataclass
class GaussianHMM:
    means: Arr
    stds: Arr
    trans: Arr  # trans[i, j] = P(j next | i now)
    start: Arr

    @property
    def k(self) -> int:
        return int(self.means.size)

    def _emit(self, x: Arr) -> Arr:
        z = (x[:, None] - self.means[None, :]) / self.stds[None, :]
        out: Arr = np.exp(-0.5 * z * z) / (self.stds[None, :] * np.sqrt(2 * np.pi))
        return np.maximum(out, 1e-300)

    def filter(self, x: Arr, prior: Arr | None = None) -> Arr:
        """Forward pass: row t = P(state | x[0..t]). Causal."""
        e = self._emit(x)
        out = np.empty_like(e)
        p = self.start if prior is None else prior @ self.trans
        for t in range(x.size):
            a = p * e[t]
            a /= a.sum()
            out[t] = a
            p = a @ self.trans
        return out

    def smooth(self, x: Arr) -> Arr:
        """Forward-backward: P(state | all of x). Uses the future: never feed this to trading logic."""
        e = self._emit(x)
        f = self.filter(x)
        b = np.ones_like(f)
        for t in range(x.size - 2, -1, -1):
            v = self.trans @ (e[t + 1] * b[t + 1])
            b[t] = v / v.sum()
        g = f * b
        out: Arr = g / g.sum(axis=1, keepdims=True)
        return out

    @property
    def high_vol_state(self) -> int:
        return int(np.argmax(self.stds))


def fit(x: Arr, k: int = 2, iters: int = 25) -> GaussianHMM:
    """Baum-Welch (EM) fit, initialised from volatility quantiles so state order is stable."""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    sd = float(np.std(x)) or 1e-12
    qs = np.quantile(np.abs(x - x.mean()), np.linspace(0.3, 0.9, k))
    m = GaussianHMM(
        means=np.full(k, float(x.mean())),
        stds=np.maximum(qs * 1.25, sd * 0.1),
        trans=np.full((k, k), 0.05 / max(k - 1, 1)) + np.eye(k) * (0.95 - 0.05 / max(k - 1, 1)),
        start=np.full(k, 1.0 / k),
    )
    for _ in range(iters):
        e = m._emit(x)
        n = x.size
        f = np.empty((n, k))
        c = np.empty(n)
        p = m.start
        for t in range(n):
            a = p * e[t]
            c[t] = a.sum()
            f[t] = a / c[t]
            p = f[t] @ m.trans
        bwd = np.ones((n, k))
        for t in range(n - 2, -1, -1):
            v = m.trans @ (e[t + 1] * bwd[t + 1])
            bwd[t] = v / c[t + 1]
        g = f * bwd
        g /= g.sum(axis=1, keepdims=True)
        xi = (f[:-1, :, None] * m.trans[None] * (e[1:] * bwd[1:])[:, None, :]) / c[1:, None, None]
        w = g.sum(axis=0) + 1e-12
        means = (g * x[:, None]).sum(axis=0) / w
        stds = np.sqrt((g * (x[:, None] - means) ** 2).sum(axis=0) / w)
        trans = xi.sum(axis=0)
        trans /= trans.sum(axis=1, keepdims=True)
        m = GaussianHMM(means, np.maximum(stds, sd * 0.05), trans, g[0])
    order = np.argsort(m.stds)  # state 0 = calmest
    return GaussianHMM(m.means[order], m.stds[order], m.trans[np.ix_(order, order)], m.start[order])


def filtered_walk_forward(returns: Arr, *, k: int = 2, train: int = 500, refit_every: int = 500) -> Arr:
    """P(high-volatility state) per bar, NaN until ``train`` bars exist. The model used for bars [s, s+refit_every)
    is fitted on returns before s only, and filtering carries its state forward: fully causal."""
    r = np.asarray(returns, dtype=float)
    n = r.size
    out = np.full(n, np.nan)
    prior: Arr | None = None
    for s in range(train, n, refit_every):
        hist = r[:s]
        m = fit(hist[np.isfinite(hist)][-2000:], k)
        if prior is None:
            prior = m.filter(np.nan_to_num(hist[-200:]))[-1]
        block = np.nan_to_num(r[s : s + refit_every])
        p = m.filter(block, prior)
        out[s : s + block.size] = p[:, m.high_vol_state]
        prior = p[-1]
    return out
