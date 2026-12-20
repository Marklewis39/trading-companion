"""Extending a broker's short history with a longer outside source (e.g. MT5 EURUSD + Dukascopy).

The stitched series uses the outside source BEFORE the stitch date and the broker from then on, and is
stored under its own explicit source name. The overlap is measured so the user can judge whether the
two sources agree: median close difference and spread difference, compared with the typical spread.
"""

from __future__ import annotations

from datetime import datetime

import pandas as pd

from app.domain.base import DomainModel

from .frames import normalize


class StitchReport(DomainModel):
    primary: str
    secondary: str
    stitch_at: datetime | None
    overlap_bars: int
    median_close_diff: float | None
    median_abs_close_diff: float | None
    median_spread_diff: float | None
    typical_spread: float | None
    warning: str | None = None


def compare(
    primary: pd.DataFrame, secondary: pd.DataFrame, primary_name: str, secondary_name: str
) -> StitchReport:
    p, s = normalize(primary), normalize(secondary)
    m = p.merge(s, on="ts_open", suffixes=("_p", "_s"))
    stitch_at = p["ts_open"].min().to_pydatetime() if not p.empty else None
    if m.empty:
        return StitchReport(
            primary=primary_name,
            secondary=secondary_name,
            stitch_at=stitch_at,
            overlap_bars=0,
            median_close_diff=None,
            median_abs_close_diff=None,
            median_spread_diff=None,
            typical_spread=None,
            warning="The two sources do not overlap, so their agreement cannot be checked.",
        )
    diff = m["close_p"] - m["close_s"]
    spread_diff = (m["spread_p"] - m["spread_s"]).dropna()
    typical = pd.concat([m["spread_p"], m["spread_s"]]).dropna()
    typical_spread = float(typical.median()) if not typical.empty else None
    abs_med = float(diff.abs().median())
    warning = None
    if typical_spread and abs_med > 3 * typical_spread:
        warning = (
            f"Prices differ by {abs_med:.5g} on average, more than 3x the typical spread ({typical_spread:.5g}). "
            "Results on the stitched history may not match what this broker would have done."
        )
    return StitchReport(
        primary=primary_name,
        secondary=secondary_name,
        stitch_at=stitch_at,
        overlap_bars=len(m),
        median_close_diff=float(diff.median()),
        median_abs_close_diff=abs_med,
        median_spread_diff=float(spread_diff.median()) if not spread_diff.empty else None,
        typical_spread=typical_spread,
        warning=warning,
    )


def stitch(
    primary: pd.DataFrame, secondary: pd.DataFrame, primary_name: str, secondary_name: str
) -> tuple[pd.DataFrame, StitchReport]:
    """Secondary bars before the primary's first bar, then the primary. Never interleaved."""
    report = compare(primary, secondary, primary_name, secondary_name)
    p, s = normalize(primary), normalize(secondary)
    if p.empty:
        return s, report
    before = s[s["ts_open"] < p["ts_open"].min()]
    return normalize(pd.concat([before, p], ignore_index=True)), report


def stitched_source_name(primary: str, secondary: str) -> str:
    return f"stitched-{primary}+{secondary}"
