"""Indicator library (T09). Batch functions in ``functions``, live versions in ``streaming``, descriptions
in ``catalog``. ``compute`` adds indicator columns to a bar DataFrame (``app.data`` format)."""

from __future__ import annotations

from typing import Any, Literal

import numpy as np
import pandas as pd

from app.data.resample import Anchor, bucket_start, to_wall
from app.domain import Timeframe

from . import functions as fn
from ._kernels import HAVE_NUMBA
from .catalog import CATALOG, Category, IndicatorInfo, volume_quality

PivotPeriod = Literal["day", "week", "month"]


def pivot_period_for(timeframe: Timeframe) -> PivotPeriod:
    """StockCharts rule: 1-15 minute charts use the prior day, 30-240 minute the prior week, daily the
    prior month."""
    if timeframe.seconds <= Timeframe.M15.seconds:
        return "day"
    if timeframe.seconds < Timeframe.D1.seconds:
        return "week"
    return "month"


def period_keys(ts: pd.Series, period: PivotPeriod, anchor: Anchor) -> pd.Series:
    wall = to_wall(ts, anchor)
    if period == "day":
        return bucket_start(wall, Timeframe.D1)
    if period == "week":
        return bucket_start(wall, Timeframe.W1)
    return wall.dt.to_period("M").dt.start_time


def prior_period_pivots(
    df: pd.DataFrame,
    *,
    period: PivotPeriod,
    anchor: Anchor = "ny_close",
    method: fn.PivotMethod = "standard",
) -> pd.DataFrame:
    """Pivot levels for every bar, from the PREVIOUS completed period (fixed for the whole period).
    The first period in the data has no levels (NaN)."""
    key = period_keys(df["ts_open"], period, anchor)
    g = df.groupby(key.to_numpy(), sort=True)
    agg = pd.DataFrame(
        {"o": g["open"].first(), "h": g["high"].max(), "l": g["low"].min(), "c": g["close"].last()}
    ).shift(1)
    levels = fn.pivot_levels(agg["h"], agg["l"], agg["c"], agg["o"], method)
    table = pd.DataFrame(levels, index=agg.index)
    return table.reindex(key.to_numpy()).reset_index(drop=True)


def compute(df: pd.DataFrame, key: str, prefix: str | None = None, **params: Any) -> pd.DataFrame:
    """Indicator ``key`` (see ``CATALOG``) for a bar frame, as columns named ``{prefix}_{output}``.
    Values during the warm-up period are set to NaN so strategies cannot use them by accident."""
    info = CATALOG[key]
    p = {**info.defaults, **params}
    h, lo, c = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    vol = (
        df["real_volume"].fillna(df["tick_volume"]).to_numpy()
        if "real_volume" in df
        else df["tick_volume"].to_numpy()
    )
    out: dict[str, Any]
    if key in ("sma", "ema", "rsi", "realized_vol", "percent_rank"):
        f = getattr(fn, key)
        out = {key: f(c, **p)}
    elif key in ("atr", "williams_r"):
        out = {key: getattr(fn, key)(h, lo, c, **p)}
    elif key == "macd":
        out = fn.macd(c, **p)
    elif key == "bollinger":
        out = fn.bollinger(c, **p)
    elif key in ("dmi", "stochastic", "keltner", "ichimoku"):
        out = getattr(fn, key)(h, lo, c, **p)
    elif key == "psar":
        out = {"psar": fn.psar(h, lo, c, **p)}
    elif key == "donchian":
        out = fn.donchian(h, lo, **p)
    elif key == "obv":
        out = {"obv": fn.obv(c, vol)}
    elif key == "fractals":
        out = fn.fractal_swings(h, lo, **p)
    else:
        raise KeyError(f"{key} needs extra inputs; call its function directly")
    warm = info.warmup_bars(**params)
    name = prefix or key
    frame = pd.DataFrame({name if len(out) == 1 else f"{name}_{o}": v for o, v in out.items()})
    if key not in ("fractals", "obv") and warm > 1:
        frame.iloc[: warm - 1] = np.nan
    return frame


__all__ = [
    "CATALOG",
    "HAVE_NUMBA",
    "Category",
    "IndicatorInfo",
    "compute",
    "fn",
    "pivot_period_for",
    "prior_period_pivots",
    "volume_quality",
]
