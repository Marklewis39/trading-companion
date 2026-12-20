from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd

from app.data import IssueKind, check_bars
from app.data.quality import coverage_by_year, gap_windows, stale
from app.data.sessions import fx_open_mask
from app.domain import Timeframe
from tests.data.helpers import make_bars


def kinds(df: pd.DataFrame, **kw: object) -> set[IssueKind]:
    return {i.kind for i in check_bars(df, Timeframe.H1, "test", **kw)}  # type: ignore[arg-type]


def week() -> pd.DataFrame:
    # Monday 6 Jan → Monday 13 Jan 2025, FX hours only (weekend removed)
    return make_bars(
        datetime(2025, 1, 6, tzinfo=UTC), datetime(2025, 1, 13, tzinfo=UTC), Timeframe.H1, fx_hours=True
    )


def test_clean_data_has_no_issues() -> None:
    assert kinds(week(), open_mask=fx_open_mask) == set()


def test_each_bad_bar_kind_is_flagged() -> None:
    df = week()
    df.loc[3, "high"] = df.loc[3, "low"] - 0.001
    df.loc[4, "close"] = df.loc[4, "high"] + 0.001
    df.loc[5, "low"] = 0.0
    df = pd.concat([df, df.iloc[[10]]], ignore_index=True)
    found = kinds(df, open_mask=fx_open_mask)
    assert {
        IssueKind.HIGH_BELOW_LOW,
        IssueKind.CLOSE_OUTSIDE_RANGE,
        IssueKind.NON_POSITIVE_PRICE,
        IssueKind.DUPLICATE_TIME,
    } <= found


def test_spike_is_flagged_but_kept() -> None:
    df = week()
    df.loc[50, "high"] = df.loc[50, "high"] * 1.2
    issues = check_bars(df, Timeframe.H1, "test", open_mask=fx_open_mask)
    spike = next(i for i in issues if i.kind is IssueKind.SPIKE)
    assert spike.count == 1 and "kept" in spike.message
    assert len(df) == len(week())


def test_weekend_is_not_a_gap_but_a_missing_weekday_hour_is() -> None:
    df = week()
    assert gap_windows(df, Timeframe.H1, fx_open_mask) == []
    holed = df.drop(index=[20, 21, 22]).reset_index(drop=True)
    gaps = gap_windows(holed, Timeframe.H1, fx_open_mask)
    assert gaps == [(df.loc[20, "ts_open"].to_pydatetime(), df.loc[22, "ts_close"].to_pydatetime())]
    issue = next(
        i for i in check_bars(holed, Timeframe.H1, "t", open_mask=fx_open_mask) if i.kind is IssueKind.GAP
    )
    assert issue.count == 3
    # without market hours the weekend would wrongly count as a gap
    assert len(gap_windows(df, Timeframe.H1, None)) == 1


def test_bad_spread() -> None:
    df = week()
    df.loc[7, "spread"] = 0.01  # ~80x the usual
    assert IssueKind.BAD_SPREAD in kinds(df, open_mask=fx_open_mask)


def test_coverage_and_stale_feed() -> None:
    df = week()
    pct, low = coverage_by_year(df, Timeframe.H1, "t", open_mask=fx_open_mask)
    assert pct == {2025: 100.0} and low == []
    thin = df.iloc[::2]
    pct, low = coverage_by_year(thin, Timeframe.H1, "t", open_mask=fx_open_mask)
    assert pct[2025] < 60 and low[0].kind is IssueKind.LOW_COVERAGE
    last = datetime(2025, 1, 8, 10, tzinfo=UTC)
    assert stale(last, datetime(2025, 1, 8, 12, tzinfo=UTC), Timeframe.H1, "t") is None
    assert stale(last, datetime(2025, 1, 8, 14, tzinfo=UTC), Timeframe.H1, "t") is not None
