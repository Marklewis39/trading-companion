"""Work out an MT5 broker's server-clock convention from its history, then convert history to UTC.

MT5 stores bar times in the broker's server wall-clock. Three conventions are common:
- ``ny_close``: GMT+2 in winter, GMT+3 while the US is on summer time (server midnight = 17:00 New York).
- ``eu_dst``:   GMT+2 / GMT+3 following EUROPEAN summer time (Athens/Helsinki clock).
- ``fixed``:    a constant offset all year (e.g. GMT+0 or GMT+2).

The two DST conventions differ only in the "mismatch weeks" (US clocks change 2–3 weeks before Europe in
March, and 1 week after in October/November), so detection works week by week.

Detection compares the broker's closes with a reference series that is known to be in UTC (Dukascopy,
another UTC-stamped source, or the live server clock) for every candidate offset and keeps the best match.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

import pandas as pd

from .frames import normalize
from .resample import from_wall

_EET = ZoneInfo("Europe/Athens")
_NY = ZoneInfo("America/New_York")

Kind = Literal["ny_close", "eu_dst", "fixed", "unknown"]


@dataclass(frozen=True)
class ServerConvention:
    kind: Kind
    fixed_hours: float | None = None
    agreement: float = 0.0  # share of weeks that fit the convention
    weeks: int = 0

    def offset_at(self, utc: datetime) -> timedelta:
        if self.kind == "ny_close":
            off = utc.astimezone(_NY).utcoffset()
            assert off is not None
            return off + timedelta(hours=7)
        if self.kind == "eu_dst":
            off = utc.astimezone(_EET).utcoffset()
            assert off is not None
            return off
        return timedelta(hours=self.fixed_hours or 0)

    def describe(self) -> str:
        if self.kind == "ny_close":
            return "GMT+2 in winter / GMT+3 in US summer time (New York close)"
        if self.kind == "eu_dst":
            return "GMT+2 in winter / GMT+3 in European summer time"
        if self.kind == "fixed":
            return f"fixed GMT{self.fixed_hours:+g}"
        return "unknown: not enough overlapping data to tell"


def expected_offset_hours(kind: Kind, utc: datetime, fixed_hours: float | None = None) -> float:
    return ServerConvention(kind, fixed_hours).offset_at(utc).total_seconds() / 3600


def weekly_offsets(
    broker: pd.DataFrame,
    reference: pd.DataFrame,
    *,
    candidates: range = range(-12, 15),
    min_matches: int = 20,
) -> dict[date, float]:
    """Best offset (hours) per week. ``broker`` has ``ts_open`` in SERVER wall time stored as if UTC;
    ``reference`` is true UTC. Same timeframe for both (H1 recommended). Weeks with too little overlap or
    no clear winner are left out."""
    b = normalize(broker)[["ts_open", "close"]]
    r = normalize(reference)[["ts_open", "close"]].rename(columns={"close": "ref"})
    b = b.assign(week=(b["ts_open"].dt.tz_localize(None).dt.to_period("W-SUN").dt.start_time.dt.date))
    out: dict[date, float] = {}
    for week, part in b.groupby("week"):
        scores: list[tuple[float, int]] = []
        for h in candidates:
            shifted = part.assign(ts_open=part["ts_open"] - pd.Timedelta(hours=h))
            m = shifted.merge(r, on="ts_open")
            if len(m) < min_matches:
                continue
            # relative error, robust to a constant price difference between sources (median removed)
            diff = m["close"] - m["ref"]
            err = float((diff - diff.median()).abs().median() / m["ref"].abs().median())
            scores.append((err, h))
        if not scores:
            continue
        scores.sort()
        best_err, best_h = scores[0]
        runner_up = scores[1][0] if len(scores) > 1 else float("inf")
        if best_err < runner_up * 0.7 or best_err == 0:
            out[week] = float(best_h)
    return out


def classify(offsets: dict[date, float], *, min_agreement: float = 0.9) -> ServerConvention:
    """Which convention explains the weekly offsets best. Each week is checked at Wednesday 12:00 UTC."""
    if not offsets:
        return ServerConvention("unknown")
    probes = {
        w: datetime.combine(w + timedelta(days=2), datetime.min.time(), UTC) + timedelta(hours=12)
        for w in offsets
    }
    n = len(offsets)
    scores: list[tuple[float, Kind, float | None]] = []
    for kind in ("ny_close", "eu_dst"):
        hits = sum(1 for w, h in offsets.items() if expected_offset_hours(kind, probes[w]) == h)
        scores.append((hits / n, kind, None))
    common, count = Counter(offsets.values()).most_common(1)[0]
    scores.append((count / n, "fixed", common))
    # prefer the DST conventions on ties (a short sample inside one season fits "fixed" too)
    rank = {"ny_close": 0, "eu_dst": 1, "fixed": 2}
    best = max(scores, key=lambda s: (round(s[0], 6), -rank[s[1]]))
    share, kind, fixed = best
    if share < min_agreement:
        return ServerConvention("unknown", agreement=share, weeks=n)
    if kind == "fixed":
        return ServerConvention("fixed", fixed, agreement=share, weeks=n)
    return ServerConvention(kind, agreement=share, weeks=n)


def to_utc(df: pd.DataFrame, convention: ServerConvention) -> pd.DataFrame:
    """Convert a frame whose ``ts_open``/``ts_close`` are server wall times (stored as if UTC) to real UTC."""
    if convention.kind == "unknown":
        raise ValueError("server time convention unknown: cannot convert to UTC safely")
    out = normalize(df)
    duration = out["ts_close"] - out["ts_open"]
    wall = out["ts_open"].dt.tz_localize(None)
    if convention.kind == "ny_close":
        utc = from_wall(wall, "ny_close")
    elif convention.kind == "eu_dst":
        utc = wall.dt.tz_localize(_EET, ambiguous=True, nonexistent="shift_forward").dt.tz_convert("UTC")
    else:
        utc = (wall - pd.Timedelta(hours=convention.fixed_hours or 0)).dt.tz_localize("UTC")
    out["ts_open"] = utc
    out["ts_close"] = utc + duration
    return normalize(out)
