"""Data-quality checks. Each problem becomes a ``QualityIssue`` for the data-health panel.
Nothing is ever deleted or "fixed" automatically: spikes and bad bars are flagged for a human to judge."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from enum import StrEnum
from typing import Any

import numpy as np
import pandas as pd

from app.domain import Timeframe
from app.domain.base import DomainModel

from .frames import normalize


class IssueKind(StrEnum):
    HIGH_BELOW_LOW = "high_below_low"
    CLOSE_OUTSIDE_RANGE = "close_outside_range"
    NON_POSITIVE_PRICE = "non_positive_price"
    DUPLICATE_TIME = "duplicate_time"
    SPIKE = "spike"
    GAP = "gap"
    BAD_SPREAD = "bad_spread"
    STALE = "stale"
    LOW_COVERAGE = "low_coverage"
    SOURCE_DISAGREEMENT = "source_disagreement"


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class QualityIssue(DomainModel):
    dataset: str
    kind: IssueKind
    severity: Severity
    message: str
    ts: datetime | None = None
    count: int = 1


OpenMask = Callable[[pd.DatetimeIndex], "np.ndarray[Any, np.dtype[np.bool_]]"]
"""Vectorised "is the market open at each of these instants?" (see ``sessions.open_mask``)."""


def _atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(
        axis=1
    )
    return tr.rolling(n, min_periods=n).mean().shift(1)  # ATR known BEFORE the bar


def check_bars(
    df: pd.DataFrame,
    timeframe: Timeframe,
    dataset: str,
    *,
    open_mask: OpenMask | None = None,
    spike_atr: float = 10.0,
    spread_max_median: float = 20.0,
    max_examples: int = 5,
) -> list[QualityIssue]:
    """All per-dataset checks. ``open_mask`` says when bars are expected (gaps outside it are normal)."""
    if df.empty:
        return []
    df = normalize(df)
    issues: list[QualityIssue] = []

    def flag(kind: IssueKind, sev: Severity, mask: pd.Series, what: str) -> None:
        n = int(mask.sum())
        if n == 0:
            return
        first = df.loc[mask, "ts_open"].iloc[0].to_pydatetime()
        examples = ", ".join(t.strftime("%Y-%m-%d %H:%M") for t in df.loc[mask, "ts_open"].head(max_examples))
        issues.append(
            QualityIssue(
                dataset=dataset,
                kind=kind,
                severity=sev,
                ts=first,
                count=n,
                message=f"{n} {what} (e.g. {examples} UTC)",
            )
        )

    flag(IssueKind.HIGH_BELOW_LOW, Severity.ERROR, df["high"] < df["low"], "bars with high below low")
    outside = (
        (df["close"] > df["high"])
        | (df["close"] < df["low"])
        | (df["open"] > df["high"])
        | (df["open"] < df["low"])
    )
    flag(IssueKind.CLOSE_OUTSIDE_RANGE, Severity.ERROR, outside, "bars with open/close outside high-low")
    flag(
        IssueKind.NON_POSITIVE_PRICE,
        Severity.ERROR,
        (df[["open", "high", "low", "close"]] <= 0).any(axis=1),
        "bars with zero or negative prices",
    )
    flag(
        IssueKind.DUPLICATE_TIME,
        Severity.ERROR,
        df["ts_open"].duplicated(keep="first"),
        "duplicated bar times",
    )

    atr = _atr(df)
    jump = (df["close"] - df["close"].shift(1)).abs()
    spike = ((df["high"] - df["low"]) > spike_atr * atr) | (jump > spike_atr * atr)
    flag(
        IssueKind.SPIKE,
        Severity.WARNING,
        spike.fillna(False),
        f"price spikes larger than {spike_atr:g}x ATR (kept)",
    )

    spread = df["spread"].dropna()
    if not spread.empty:
        med = float(spread.median())
        bad = (df["spread"] < 0) | ((df["spread"] > spread_max_median * med) if med > 0 else False)
        flag(
            IssueKind.BAD_SPREAD,
            Severity.WARNING,
            bad.fillna(False),
            f"bars with negative spread or > {spread_max_median:g}x median",
        )

    issues += gaps(df, timeframe, dataset, open_mask=open_mask, max_examples=max_examples)
    return issues


def missing_bar_times(
    df: pd.DataFrame, timeframe: Timeframe, open_mask: OpenMask | None = None
) -> pd.DatetimeIndex:
    """Bar open times that should exist (market open) between the first and last bar, but do not."""
    if df.empty or timeframe in (Timeframe.D1, Timeframe.W1):
        return pd.DatetimeIndex([], tz="UTC")
    expected = pd.date_range(df["ts_open"].min(), df["ts_open"].max(), freq=f"{timeframe.seconds}s")
    missing = expected.difference(pd.DatetimeIndex(df["ts_open"]))
    if open_mask is not None and len(missing):
        # expected only if the market is open for the WHOLE bar (its start and just before its end)
        last_moment = missing + pd.Timedelta(seconds=timeframe.seconds) - pd.Timedelta(seconds=1)
        missing = missing[open_mask(missing) & open_mask(last_moment)]
    return pd.DatetimeIndex(missing)


def gaps(
    df: pd.DataFrame, timeframe: Timeframe, dataset: str, *, open_mask: OpenMask | None, max_examples: int = 5
) -> list[QualityIssue]:
    missing = missing_bar_times(df, timeframe, open_mask)
    if not len(missing):
        return []
    runs = _runs(missing, timeframe)
    examples = ", ".join(f"{s:%Y-%m-%d %H:%M}→{e:%H:%M}" for s, e in runs[:max_examples])
    return [
        QualityIssue(
            dataset=dataset,
            kind=IssueKind.GAP,
            severity=Severity.WARNING,
            ts=runs[0][0].to_pydatetime(),
            count=len(missing),
            message=f"{len(missing)} missing bars in {len(runs)} gaps while the market was open (e.g. {examples} UTC)",
        )
    ]


def _runs(missing: pd.DatetimeIndex, timeframe: Timeframe) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Group consecutive missing times into (first open, last close) runs."""
    step = pd.Timedelta(seconds=timeframe.seconds)
    runs: list[tuple[pd.Timestamp, pd.Timestamp]] = []
    start = prev = missing[0]
    for t in missing[1:]:
        if t - prev != step:
            runs.append((start, prev + step))
            start = t
        prev = t
    runs.append((start, prev + step))
    return runs


def gap_windows(
    df: pd.DataFrame, timeframe: Timeframe, open_mask: OpenMask | None
) -> list[tuple[datetime, datetime]]:
    """Missing-bar runs as (start, end) windows, for repair downloads."""
    missing = missing_bar_times(df, timeframe, open_mask)
    return (
        [(s.to_pydatetime(), e.to_pydatetime()) for s, e in _runs(missing, timeframe)] if len(missing) else []
    )


def stale(
    last_bar_close: datetime | None, now: datetime, timeframe: Timeframe, dataset: str, *, factor: float = 3
) -> QualityIssue | None:
    """Live feed check: no new bar for more than ``factor`` x the bar length while the market is open."""
    if last_bar_close is None:
        return None
    lag = now - last_bar_close
    if lag <= timeframe.delta * factor:
        return None
    return QualityIssue(
        dataset=dataset,
        kind=IssueKind.STALE,
        severity=Severity.WARNING,
        ts=last_bar_close,
        message=f"no new {timeframe.value} bar for {lag} while the market is open",
    )


def coverage_by_year(
    df: pd.DataFrame, timeframe: Timeframe, dataset: str, *, open_mask: OpenMask | None, min_pct: float = 95.0
) -> tuple[dict[int, float], list[QualityIssue]]:
    """Percentage of expected bars present per calendar year (between the first and last bar)."""
    if df.empty or timeframe in (Timeframe.D1, Timeframe.W1):
        return {}, []
    df = normalize(df)
    missing = missing_bar_times(df, timeframe, open_mask)
    have = df.groupby(df["ts_open"].dt.year).size()
    lost = pd.Series(missing.year).value_counts() if len(missing) else pd.Series(dtype="int64")
    pct = {int(y): round(100 * int(n) / (int(n) + int(lost.get(y, 0))), 2) for y, n in have.items()}
    issues = [
        QualityIssue(
            dataset=dataset,
            kind=IssueKind.LOW_COVERAGE,
            severity=Severity.WARNING,
            message=f"{year}: only {p:.1f}% of expected bars present",
        )
        for year, p in pct.items()
        if p < min_pct
    ]
    return pct, issues
