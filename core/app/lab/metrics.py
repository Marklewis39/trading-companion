"""Performance metrics for backtests and the validation lab (T13). Formulas follow the knowledge base (Risk):

- returns are daily, from the last equity of each calendar day (open P&L included);
- Sharpe = mean / std (ddof 1) x sqrt(252); Sortino uses the downside deviation sqrt(mean(min(r, 0)^2));
- CAGR = (end / start) ^ (365.25 / days) - 1; Calmar = CAGR / max drawdown;
- drawdown = 1 - equity / running peak; duration = longest time from a peak to the next new high (or the end);
- Ulcer index = sqrt(mean(drawdown_% ^ 2));
- profit factor = gross wins / gross losses on net trade P&L; expectancy in R = mean of net P&L / initial risk.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Protocol

import numpy as np
import pandas as pd

PERIODS_PER_YEAR = 252


class TradeLike(Protocol):
    @property
    def net(self) -> float: ...
    @property
    def gross(self) -> float: ...
    @property
    def r(self) -> float | None: ...

    commission: float
    swap: float
    spread_cost: float
    slippage_cost: float


def _f(x: float) -> float | None:
    return None if x is None or not math.isfinite(x) else float(x)


def daily_returns(equity: pd.Series) -> pd.Series:
    """``equity`` indexed by UTC time. Last value per calendar day; the first day's return is against the start."""
    e = equity.groupby(equity.index.normalize()).last()
    return e.pct_change().dropna()


def drawdowns(equity: pd.Series) -> tuple[pd.Series, float, float]:
    """(drawdown series as a fraction, max depth, longest duration in days)."""
    peak = equity.cummax()
    dd = 1 - equity / peak
    longest, start = 0.0, None
    times = equity.index
    prev = times[0] if len(times) else None
    for t, d in zip(times, dd.to_numpy(), strict=True):
        if d > 0 and start is None:
            start = prev
        elif d <= 0 and start is not None:
            longest = max(longest, (t - start).total_seconds() / 86400)
            start = None
        prev = t
    if start is not None:
        longest = max(longest, (times[-1] - start).total_seconds() / 86400)
    return dd, float(dd.max()) if len(dd) else 0.0, longest


def sharpe(r: pd.Series | np.ndarray[Any, Any], periods: int = PERIODS_PER_YEAR) -> float | None:
    a = np.asarray(r, float)
    if a.size < 2 or a.std(ddof=1) == 0:
        return None
    return float(a.mean() / a.std(ddof=1) * math.sqrt(periods))


def sortino(r: pd.Series | np.ndarray[Any, Any], periods: int = PERIODS_PER_YEAR) -> float | None:
    a = np.asarray(r, float)
    if a.size < 2:
        return None
    down = math.sqrt(float(np.mean(np.minimum(a, 0) ** 2)))
    return None if down == 0 else float(a.mean() / down * math.sqrt(periods))


def longest_losing_streak(nets: Sequence[float]) -> int:
    best = cur = 0
    for x in nets:
        cur = cur + 1 if x < 0 else 0
        best = max(best, cur)
    return best


def compute(equity: pd.DataFrame, trades: Sequence[TradeLike], start_balance: float) -> dict[str, Any]:
    """``equity``: columns time, equity (and optionally open_positions). Returns plain numbers (None = not enough
    data), fractions for percentages."""
    out: dict[str, Any] = {}
    if equity.empty:
        return {"trades": len(trades)}
    e = pd.Series(
        equity["equity"].to_numpy(float), index=pd.DatetimeIndex(pd.to_datetime(equity["time"], utc=True))
    )
    first = pd.Series(
        [start_balance], index=[e.index[0].normalize() - pd.Timedelta(seconds=1)]
    )  # the day before
    e_full = pd.concat([first, e])
    days = max((e.index[-1] - e.index[0]).total_seconds() / 86400, 1e-9)
    total = float(e.iloc[-1] / start_balance - 1)
    cagr = (e.iloc[-1] / start_balance) ** (365.25 / days) - 1 if e.iloc[-1] > 0 else -1.0
    r = daily_returns(e_full)
    dd, depth, duration = drawdowns(e_full)
    monthly = e_full.groupby(e_full.index.tz_convert(None).to_period("M").astype(str)).last()
    mret = monthly.pct_change()
    mret.iloc[0] = monthly.iloc[0] / start_balance - 1
    nets = [t.net for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x < 0]
    rs = [t.r for t in trades if t.r is not None]
    gross = sum(t.gross for t in trades)
    costs = sum(-t.commission - t.swap + t.spread_cost + t.slippage_cost for t in trades)
    months = days / (365.25 / 12)
    out |= {
        "total_return": total, "cagr": _f(float(cagr)), "sharpe": sharpe(r), "sortino": sortino(r),
        "max_drawdown": depth, "max_drawdown_days": duration,
        "calmar": _f(float(cagr) / depth) if depth > 0 else None,
        "ulcer_index": float(math.sqrt(float(np.mean((dd.to_numpy() * 100) ** 2)))),
        "trades": len(trades), "win_rate": len(wins) / len(nets) if nets else None,
        "profit_factor": (sum(wins) / -sum(losses)) if losses else (None if not wins else math.inf),
        "avg_win": float(np.mean(wins)) if wins else None, "avg_loss": float(np.mean(losses)) if losses else None,
        "expectancy_r": float(np.mean(rs)) if rs else None, "trades_per_month": len(trades) / months if months else None,
        "time_in_market": float((equity["open_positions"] > 0).mean()) if "open_positions" in equity else None,
        "worst_month": float(mret.min()) if len(mret) else None,
        "worst_month_label": str(mret.idxmin()) if len(mret) else None,
        "longest_losing_streak": longest_losing_streak(nets),
        "gross_pnl": gross, "net_pnl": sum(nets), "costs": costs,
        "cost_share": costs / abs(gross) if gross else None,
        "monthly_returns": {k: float(v) for k, v in mret.items()},
    }  # fmt: skip
    if out["profit_factor"] is not None and math.isinf(out["profit_factor"]):
        out["profit_factor"] = None  # no losing trade: undefined, not "infinite edge"
    return out
