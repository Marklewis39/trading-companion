"""Bar arrays plus the ATRs every detector needs, computed once."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from app.analysis.indicators import functions as fn

Arr = np.ndarray[Any, np.dtype[np.float64]]


@dataclass
class Bars:
    o: Arr
    h: Arr
    l: Arr  # noqa: E741
    c: Arr
    v: Arr
    digits: int = 5
    ts: pd.Series | None = None
    atr: Arr = field(init=False)  # ATR(14): sizes candles, gaps, tolerances
    atr_long: Arr = field(init=False)  # ATR(200): "equal" highs/lows tolerance
    period_starts: dict[str, Any] = field(
        default_factory=dict, repr=False
    )  # day/week of every bar, once worked out

    def __post_init__(self) -> None:
        self.atr = fn.atr(self.h, self.l, self.c, 14)
        long = fn.atr(self.h, self.l, self.c, 200)
        self.atr_long = np.where(np.isnan(long), self.atr, long)  # short history: fall back to ATR(14)

    @classmethod
    def from_frame(cls, df: pd.DataFrame, digits: int = 5) -> Bars:
        def col(name: str) -> Arr:
            return np.ascontiguousarray(df[name].to_numpy(dtype=np.float64))

        if "real_volume" in df and df["real_volume"].notna().any():
            vol = df["real_volume"].fillna(df.get("tick_volume", 0)).to_numpy(dtype=np.float64)
        elif "tick_volume" in df:
            vol = df["tick_volume"].to_numpy(dtype=np.float64)
        else:
            vol = np.full(len(df), np.nan)
        ts = df["ts_open"].reset_index(drop=True) if "ts_open" in df else None
        return cls(col("open"), col("high"), col("low"), col("close"), vol, digits, ts)

    def __len__(self) -> int:
        return int(self.c.shape[0])

    def atr_at(self, i: int) -> float:
        a = float(self.atr[i]) if 0 <= i < len(self) else float("nan")
        if np.isfinite(a) and a > 0:
            return a
        lo = max(0, i - 13)
        rng = self.h[lo : i + 1] - self.l[lo : i + 1]
        return float(np.mean(rng)) if rng.size else 0.0  # warm-up: mean range so far
