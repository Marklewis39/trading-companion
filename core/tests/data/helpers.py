"""Synthetic bar series for data tests."""

from __future__ import annotations

import math
from datetime import datetime

import numpy as np
import pandas as pd

from app.data import normalize
from app.data.sessions import fx_open_mask
from app.domain import Timeframe


def make_bars(
    start: datetime,
    end: datetime,
    timeframe: Timeframe = Timeframe.M1,
    *,
    fx_hours: bool = False,
    seed: int = 1,
    price: float = 1.1,
    vol: float = 0.0002,
) -> pd.DataFrame:
    """Random-walk bars with ts_open in [start, end). ``fx_hours`` drops the FX weekend."""
    idx = pd.date_range(start, end, freq=f"{timeframe.seconds}s", inclusive="left", tz="UTC")
    if fx_hours:
        last = idx + pd.Timedelta(seconds=timeframe.seconds - 1)
        idx = idx[fx_open_mask(idx) & fx_open_mask(last)]
    rng = np.random.default_rng(seed)
    steps = rng.normal(0, vol * math.sqrt(timeframe.seconds / 60), len(idx))
    close = price * np.exp(np.cumsum(steps))
    open_ = np.concatenate([[price], close[:-1]])
    wiggle = np.abs(rng.normal(0, vol / 2, len(idx))) * price
    high = np.maximum(open_, close) + wiggle
    low = np.minimum(open_, close) - wiggle
    return normalize(
        pd.DataFrame(
            {
                "ts_open": idx,
                "ts_close": idx + pd.Timedelta(seconds=timeframe.seconds),
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "tick_volume": rng.integers(1, 100, len(idx)),
                "spread": np.full(len(idx), 0.00012),
            }
        )
    )
