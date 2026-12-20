"""Higher timeframes from lower ones, without lookahead.

Rules (knowledge base: lookahead):
- Bars are labelled by CLOSE time for consumers. A higher-timeframe bar is only usable once it has closed;
  a still-forming bar carries ``complete=False`` and is dropped unless explicitly asked for.
- Day/week boundaries depend on the market: FX/metals/CFDs use the 17:00 New York close ("ny_close":
  the broker-server midnight of GMT+2/+3 brokers, so DST is handled); crypto uses 00:00 UTC ("utc").
  A fixed offset (``timedelta``) covers brokers whose server clock never changes.
- ``align_mtf`` is the ONLY approved way to put two timeframes side by side.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

import pandas as pd

from app.domain import Timeframe

from .frames import empty_frame, normalize

Anchor = Literal["utc", "ny_close"] | timedelta

_NY = "America/New_York"
_SEVEN_H = pd.Timedelta(hours=7)


def server_offset(ts: pd.Series, anchor: Anchor) -> pd.Series:
    """Offset of the anchor's wall clock from UTC at each instant (vectorised)."""
    if isinstance(anchor, timedelta):
        return pd.Series(pd.Timedelta(anchor), index=ts.index)
    if anchor == "utc":
        return pd.Series(pd.Timedelta(0), index=ts.index)
    naive_utc = ts.dt.tz_convert("UTC").dt.tz_localize(None)
    naive_ny = ts.dt.tz_convert(_NY).dt.tz_localize(None)
    return (naive_ny - naive_utc) + _SEVEN_H


def to_wall(ts: pd.Series, anchor: Anchor) -> pd.Series:
    """UTC instants → anchor wall-clock time (naive)."""
    return ts.dt.tz_convert("UTC").dt.tz_localize(None) + server_offset(ts, anchor)


def from_wall(wall: pd.Series, anchor: Anchor) -> pd.Series:
    """Anchor wall-clock time (naive) → UTC instants. For ny_close the offset is +2h or +3h."""
    if isinstance(anchor, timedelta) or anchor == "utc":
        off = pd.Timedelta(anchor) if isinstance(anchor, timedelta) else pd.Timedelta(0)
        return (wall - off).dt.tz_localize("UTC")
    winter = (wall - pd.Timedelta(hours=2)).dt.tz_localize("UTC")
    summer = (wall - pd.Timedelta(hours=3)).dt.tz_localize("UTC")
    ok = server_offset(summer, anchor) == pd.Timedelta(hours=3)
    return summer.where(ok, winter)


def bucket_start(wall: pd.Series, target: Timeframe) -> pd.Series:
    if target is Timeframe.W1:
        return wall.dt.to_period("W-SUN").dt.start_time  # weeks start Monday 00:00 wall (= Sun 17:00 NY)
    if target is Timeframe.D1:
        return wall.dt.floor("D")
    return wall.dt.floor(f"{target.seconds}s")


def _period(target: Timeframe) -> pd.Timedelta:
    return pd.Timedelta(seconds=target.seconds)


def resample(
    df: pd.DataFrame, target: Timeframe, anchor: Anchor = "utc", *, as_of: datetime | None = None
) -> pd.DataFrame:
    """Build ``target`` bars from finer bars. ``complete`` is True only for buckets that have ended by
    ``as_of`` (default: the close of the newest input bar). Input bars closing after ``as_of`` are ignored."""
    if df.empty:
        return empty_frame()
    df = normalize(df)
    if as_of is not None:
        df = df[df["ts_close"] <= pd.Timestamp(as_of)]
        if df.empty:
            return empty_frame()
    wall = to_wall(df["ts_open"], anchor)
    start_wall = bucket_start(wall, target)
    g = df.groupby(start_wall.to_numpy(), sort=True)
    out = pd.DataFrame(
        {
            "open": g["open"].first(),
            "high": g["high"].max(),
            "low": g["low"].min(),
            "close": g["close"].last(),
            "tick_volume": g["tick_volume"].sum(),
            "real_volume": g["real_volume"].sum(min_count=1),
            "spread": g["spread"].median(),
        }
    )
    walls = pd.Series(out.index, index=out.index)
    out["ts_open"] = from_wall(walls, anchor)
    out["ts_close"] = from_wall(walls + _period(target), anchor)
    reference = pd.Timestamp(as_of) if as_of is not None else df["ts_close"].max()
    out["complete"] = out["ts_close"] <= reference
    return normalize(out.reset_index(drop=True))


def align_mtf(base: pd.DataFrame, higher: pd.DataFrame, prefix: str) -> pd.DataFrame:
    """For each base bar, attach the newest COMPLETE higher-timeframe bar that closed at or before the base
    bar's close (backward as-of join on close times). Columns are added as ``{prefix}_{column}``."""
    base = normalize(base)
    h = normalize(higher)
    h = h[h["complete"]]
    cols = ["ts_close", "open", "high", "low", "close", "tick_volume", "real_volume", "spread"]
    right = h[cols].rename(columns={c: f"{prefix}_{c}" for c in cols})
    return pd.merge_asof(
        base.sort_values("ts_close"),
        right.sort_values(f"{prefix}_ts_close"),
        left_on="ts_close",
        right_on=f"{prefix}_ts_close",
        direction="backward",
        allow_exact_matches=True,
    ).reset_index(drop=True)


@dataclass
class IncrementalResampler:
    """Live counterpart of ``resample``: feed finer bars one at a time; a higher bar is emitted the moment
    it closes (a finer bar ending exactly at the bucket end, or the first bar of a later bucket)."""

    target: Timeframe
    anchor: Anchor = "utc"
    _wall: pd.Timestamp | None = None
    _rows: list[dict[str, object]] = field(default_factory=list)

    def push(self, bar: dict[str, object]) -> pd.DataFrame | None:
        ts_open = pd.Series([pd.Timestamp(bar["ts_open"])])
        wall = bucket_start(to_wall(ts_open, self.anchor), self.target).iloc[0]
        emitted = None
        if self._wall is not None and wall != self._wall:
            emitted = self._flush()
        self._wall = wall
        self._rows.append(bar)
        end = from_wall(pd.Series([wall + _period(self.target)]), self.anchor).iloc[0]
        if pd.Timestamp(bar["ts_close"]) >= end:
            done = self._flush()
            emitted = done if emitted is None else pd.concat([emitted, done], ignore_index=True)
        return emitted

    def _flush(self) -> pd.DataFrame | None:
        if not self._rows:
            return None
        part = pd.DataFrame(self._rows)
        self._rows = []
        self._wall = None
        res = resample(part, self.target, self.anchor)
        res["complete"] = True  # the bucket has ended in time, even if some finer bars were missing
        return res
