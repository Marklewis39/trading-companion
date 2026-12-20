"""Bars as pandas DataFrames: the format used for storage, analysis and backtests.

Columns (one row per bar, sorted by ``ts_open``, all times UTC):
    ts_open, ts_close      datetime64[ns, UTC]; bars are LABELLED BY CLOSE TIME for consumers
    open, high, low, close float64 (BID prices unless the source says otherwise)
    tick_volume            int64   (MT5: number of price changes, NOT traded volume)
    real_volume            float64 (exchange volume; NaN when the source has none)
    spread                 float64 (price units; NaN when unknown)
    complete               bool    (False only for a higher-timeframe bar that is still forming)

Orders and money stay in Decimal (``app.domain``); analysis uses floats.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal

import pandas as pd

from app.domain import Bar

PRICE_COLUMNS = ["open", "high", "low", "close"]
BAR_COLUMNS = ["ts_open", "ts_close", *PRICE_COLUMNS, "tick_volume", "real_volume", "spread", "complete"]


def empty_frame() -> pd.DataFrame:
    return normalize(pd.DataFrame({c: [] for c in BAR_COLUMNS}))


def normalize(df: pd.DataFrame) -> pd.DataFrame:
    """Coerce dtypes, add missing optional columns, sort and index 0..n-1 (duplicates are kept)."""
    out = df.copy()
    for col in ("ts_open", "ts_close"):
        out[col] = pd.to_datetime(out[col], utc=True).astype("datetime64[ns, UTC]")
    for col in PRICE_COLUMNS:
        out[col] = out[col].astype("float64")
    for col, default in (
        ("tick_volume", 0),
        ("real_volume", float("nan")),
        ("spread", float("nan")),
        ("complete", True),
    ):
        if col not in out:
            out[col] = default
    out["tick_volume"] = out["tick_volume"].fillna(0).astype("int64")
    for col in ("real_volume", "spread"):
        out[col] = out[col].astype("float64")
    out["complete"] = out["complete"].fillna(True).astype("bool")
    return out[BAR_COLUMNS].sort_values("ts_open", kind="stable").reset_index(drop=True)


def bars_to_frame(bars: Iterable[Bar]) -> pd.DataFrame:
    rows = [
        {
            "ts_open": b.ts_open,
            "ts_close": b.ts_close,
            "open": float(b.open),
            "high": float(b.high),
            "low": float(b.low),
            "close": float(b.close),
            "tick_volume": b.tick_volume,
            "real_volume": float(b.real_volume) if b.real_volume is not None else float("nan"),
            "spread": float(b.spread) if b.spread is not None else float("nan"),
            "complete": b.complete,
        }
        for b in bars
    ]
    return normalize(pd.DataFrame(rows)) if rows else empty_frame()


def frame_to_bars(df: pd.DataFrame, digits: int | None = None) -> list[Bar]:
    """Back to domain Bars (e.g. for the paper broker). Invalid rows raise, so check quality first."""

    def dec(x: float) -> Decimal:
        return Decimal(str(round(x, digits))) if digits is not None else Decimal(repr(x))

    out = []
    for r in df.itertuples(index=False):
        out.append(
            Bar(
                ts_open=r.ts_open.to_pydatetime(),
                ts_close=r.ts_close.to_pydatetime(),
                open=dec(r.open),
                high=dec(r.high),
                low=dec(r.low),
                close=dec(r.close),
                tick_volume=int(r.tick_volume),
                real_volume=None if pd.isna(r.real_volume) else dec(r.real_volume),
                spread=None if pd.isna(r.spread) else dec(r.spread),
                complete=bool(r.complete),
            )
        )
    return out
