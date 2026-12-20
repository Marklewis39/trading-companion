"""Vectorised Monte Carlo of one trade (T28), reused by the account goal planner (T15).

Price paths are built by BLOCK-BOOTSTRAPPING whole historical bars (open gap, high, low and close relative to
the previous close, in log terms), so fat tails, volatility clustering and intrabar ranges are kept. Returns
are de-meaned (zero drift: no invented edge) and rescaled to the current volatility.

Each path ends at the first touch of the stop or target, or at the time limit (closed at market). If one
bar touches both, the STOP counts first (intrabar order is unknown: be conservative). Stops fill at the
worse of the stop and the bar's open, so gaps through the stop (weekends, news) cost what they really cost.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray

F64 = NDArray[np.float64]


@dataclass(frozen=True)
class BarReturns:
    """Per-bar log moves relative to the PREVIOUS close: open gap, high, low, close."""

    o: F64
    h: F64
    lo: F64
    c: F64

    @classmethod
    def from_ohlc(cls, open_: F64, high: F64, low: F64, close: F64) -> BarReturns:
        prev = close[:-1]
        return cls(
            o=np.log(open_[1:] / prev),
            h=np.log(high[1:] / prev),
            lo=np.log(low[1:] / prev),
            c=np.log(close[1:] / prev),
        )

    @classmethod
    def random_walk(cls, n: int, sigma: float, rng: np.random.Generator) -> BarReturns:
        """Gaussian steps without intrabar range (tests: gambler's-ruin check)."""
        c = rng.normal(0.0, sigma, n)
        return cls(o=np.zeros(n), h=np.maximum(c, 0.0), lo=np.minimum(c, 0.0), c=c)

    def __len__(self) -> int:
        return int(self.c.shape[0])

    @property
    def sigma(self) -> float:
        return float(np.std(self.c, ddof=1))

    def ewma_sigma(self, lam: float = 0.94) -> float:
        """RiskMetrics EWMA volatility of close moves (the current-volatility forecast)."""
        var = float(np.var(self.c[:30], ddof=1)) if len(self) > 30 else float(np.var(self.c))
        for x in self.c[30:]:
            var = lam * var + (1 - lam) * float(x) * float(x)
        return math.sqrt(var)

    def demeaned_scaled(self, scale: float) -> BarReturns:
        m = float(np.mean(self.c))
        return BarReturns(
            o=(self.o - m) * scale, h=(self.h - m) * scale, lo=(self.lo - m) * scale, c=(self.c - m) * scale
        )

    def has_crash_days(self, k: float = 6.0) -> bool:
        """True when the sample holds moves beyond k standard deviations (March-2020-type days)."""
        return bool(np.any(np.abs(self.c) > k * self.sigma))


@dataclass(frozen=True)
class Jump:
    """An extra move at ``step`` (news release, weekend gap). ``sizes`` are log moves drawn per path."""

    step: int
    sizes: F64


@dataclass(frozen=True)
class Carry:
    """A money cost (positive = paid) charged to every path still open after ``step`` (swap, funding)."""

    step: int
    cost: float


@dataclass(frozen=True)
class TradeSpec:
    """Prices are BID prices; ``spread`` is added when buying (entry long, exit short)."""

    direction: int  # +1 buy, -1 sell
    entry_bid: float
    spread: float
    stop: float
    target: float
    money_per_price_unit: float  # for the planned size, account currency
    fixed_costs: float = 0.0  # commission + slippage, account currency


@dataclass
class SimResult:
    n: int
    p_target: float
    p_stop: float
    p_timeout: float
    pnl: F64 = field(repr=False)
    exit_step: NDArray[np.int64] = field(repr=False)
    outcome: NDArray[np.int8] = field(repr=False)  # 1 target, -1 stop, 0 timeout
    crash_days: bool = False

    def interval(self, p: float) -> tuple[float, float]:
        """95% Monte Carlo interval of a simulated probability."""
        half = 1.96 * math.sqrt(max(p * (1 - p), 1e-12) / self.n)
        return max(0.0, p - half), min(1.0, p + half)

    @property
    def ev(self) -> float:
        return float(np.mean(self.pnl))

    def percentile(self, q: float) -> float:
        return float(np.percentile(self.pnl, q))

    @property
    def mean_bars_held(self) -> float:
        return float(np.mean(self.exit_step + 1))


def block_bootstrap_indices(
    n_hist: int, n_paths: int, n_steps: int, block: int, rng: np.random.Generator
) -> NDArray[np.int64]:
    """Indices into the history: each path is made of consecutive runs of ``block`` bars from random starts."""
    block = max(1, min(block, n_hist))
    n_blocks = -(-n_steps // block)
    starts = rng.integers(0, n_hist - block + 1, size=(n_paths, n_blocks))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]).reshape(n_paths, n_blocks * block)
    return idx[:, :n_steps]


CHUNK_CELLS = 2_000_000  # paths x steps per batch: keeps memory near 100 MB for long windows


def simulate(
    trade: TradeSpec,
    hist: BarReturns,
    n_steps: int,
    *,
    n_paths: int = 10_000,
    block: int = 24,
    target_sigma: float | None = None,
    jumps: tuple[Jump, ...] = (),
    carries: tuple[Carry, ...] = (),
    seed: int | None = None,
) -> SimResult:
    if n_steps < 1 or len(hist) < 2:
        raise ValueError("need at least one step and two bars of history")
    rng = np.random.default_rng(seed)
    per = max(1, CHUNK_CELLS // n_steps)
    parts = []
    for start in range(0, n_paths, per):
        k = min(per, n_paths - start)
        js = tuple(Jump(j.step, j.sizes[start : start + k]) for j in jumps)
        parts.append(_simulate_chunk(trade, hist, n_steps, n_paths=k, block=block, target_sigma=target_sigma,
                                     jumps=js, carries=carries, rng=rng))  # fmt: skip
    pnl = np.concatenate([p.pnl for p in parts])
    exit_step = np.concatenate([p.exit_step for p in parts])
    outcome = np.concatenate([p.outcome for p in parts])
    return SimResult(
        n=n_paths,
        p_target=float(np.mean(outcome == 1)),
        p_stop=float(np.mean(outcome == -1)),
        p_timeout=float(np.mean(outcome == 0)),
        pnl=pnl,
        exit_step=exit_step,
        outcome=outcome,
        crash_days=parts[0].crash_days,
    )


def _simulate_chunk(
    trade: TradeSpec,
    hist: BarReturns,
    n_steps: int,
    *,
    n_paths: int = 10_000,
    block: int = 24,
    target_sigma: float | None = None,
    jumps: tuple[Jump, ...] = (),
    carries: tuple[Carry, ...] = (),
    rng: np.random.Generator,
) -> SimResult:
    scale = 1.0 if target_sigma is None or hist.sigma == 0 else target_sigma / hist.sigma
    r = hist.demeaned_scaled(scale)
    idx = block_bootstrap_indices(len(r), n_paths, n_steps, block, rng)
    c = r.c[idx]
    o = r.o[idx]
    h = r.h[idx]
    lo = r.lo[idx]
    for j in jumps:
        if 0 <= j.step < n_steps:
            # the jump happens at the start of that bar: the whole bar shifts
            o[:, j.step] += j.sizes
            h[:, j.step] += np.maximum(j.sizes, 0.0)
            lo[:, j.step] += np.minimum(j.sizes, 0.0)
            c[:, j.step] += j.sizes
    prev = np.empty_like(c)
    prev[:, 0] = 0.0
    np.cumsum(c[:, :-1], axis=1, out=prev[:, 1:])
    base = math.log(trade.entry_bid)
    # bid prices of each bar's open, high, low, close
    p_open = np.exp(base + prev + o)
    p_high = np.exp(base + prev + h)
    p_low = np.exp(base + prev + lo)
    p_close = np.exp(base + prev + c)
    del prev, o, h, lo, c

    d, sp = trade.direction, trade.spread
    if d > 0:
        entry = trade.entry_bid + sp
        stop_hit = p_low <= trade.stop
        tgt_hit = p_high >= trade.target
    else:
        entry = trade.entry_bid
        stop_hit = p_high + sp >= trade.stop
        tgt_hit = p_low + sp <= trade.target
    big = n_steps + 1
    first_stop = np.where(stop_hit.any(axis=1), stop_hit.argmax(axis=1), big)
    first_tgt = np.where(tgt_hit.any(axis=1), tgt_hit.argmax(axis=1), big)
    stopped = (first_stop <= first_tgt) & (first_stop < big)  # same bar → stop first
    targeted = (first_tgt < first_stop) & (first_tgt < big)
    exit_step = np.where(stopped, first_stop, np.where(targeted, first_tgt, n_steps - 1)).astype(np.int64)
    rows = np.arange(n_paths)
    bar_open = p_open[rows, exit_step]
    if d > 0:
        stop_fill = np.minimum(trade.stop, bar_open)  # gap through the stop fills at the open
        timeout_px = p_close[:, -1]
    else:
        stop_fill = np.maximum(trade.stop, bar_open + sp)
        timeout_px = p_close[:, -1] + sp
    exit_px = np.where(stopped, stop_fill, np.where(targeted, trade.target, timeout_px))
    pnl = (exit_px - entry) * d * trade.money_per_price_unit - trade.fixed_costs
    for cy in carries:
        pnl = pnl - np.where(exit_step > cy.step, cy.cost, 0.0)
    outcome = np.where(stopped, -1, np.where(targeted, 1, 0)).astype(np.int8)
    return SimResult(
        n=n_paths,
        p_target=float(np.mean(targeted)),
        p_stop=float(np.mean(stopped)),
        p_timeout=float(np.mean(~stopped & ~targeted)),
        pnl=pnl,
        exit_step=exit_step,
        outcome=outcome,
        crash_days=hist.has_crash_days(),
    )


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = successes / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, mid - half), min(1.0, mid + half)


@dataclass(frozen=True)
class BaseRate:
    wins: int
    n: int

    @property
    def p(self) -> float:
        return self.wins / self.n if self.n else 0.0

    @property
    def interval(self) -> tuple[float, float]:
        return wilson(self.wins, self.n)


def historical_base_rate(
    close: F64, high: F64, low: F64, atr: F64, direction: int, stop_atr: float, target_atr: float,
    n_steps: int, every: int = 5,
) -> BaseRate:  # fmt: skip
    """How often, in this symbol's own history, a move of ``target_atr`` ATRs came before ``stop_atr`` ATRs
    within ``n_steps`` bars (same direction, entries every ``every`` bars, stop first on ties). Trades that
    hit neither are left out, like the T27 base-rate method."""
    wins = n = 0
    last = close.shape[0] - n_steps - 1
    for i in range(30, last, every):
        a = atr[i]
        if not np.isfinite(a) or a <= 0:
            continue
        e = close[i]
        hi = high[i + 1 : i + 1 + n_steps]
        lw = low[i + 1 : i + 1 + n_steps]
        if direction > 0:
            s_hit, t_hit = lw <= e - stop_atr * a, hi >= e + target_atr * a
        else:
            s_hit, t_hit = hi >= e + stop_atr * a, lw <= e - target_atr * a
        fs = int(s_hit.argmax()) if s_hit.any() else n_steps
        ft = int(t_hit.argmax()) if t_hit.any() else n_steps
        if fs == ft == n_steps:
            continue
        n += 1
        wins += int(ft < fs)
    return BaseRate(wins=wins, n=n)
