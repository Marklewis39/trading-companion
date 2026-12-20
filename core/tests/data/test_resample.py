"""Resampling, day/week boundaries across DST, and the no-lookahead guarantees."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from app.data import IncrementalResampler, align_mtf, resample
from app.domain import Timeframe
from tests.data.helpers import make_bars


def ts(s: str) -> pd.Timestamp:
    return pd.Timestamp(s, tz="UTC")


def test_m1_to_h1_matches_ohlc_rules() -> None:
    m1 = make_bars(datetime(2025, 1, 6, tzinfo=UTC), datetime(2025, 1, 6, 3, tzinfo=UTC))
    h1 = resample(m1, Timeframe.H1)
    assert len(h1) == 3 and h1["complete"].all()
    first = m1.iloc[:60]
    assert h1.loc[0, "open"] == first["open"].iloc[0]
    assert h1.loc[0, "high"] == first["high"].max()
    assert h1.loc[0, "low"] == first["low"].min()
    assert h1.loc[0, "close"] == first["close"].iloc[-1]
    assert h1.loc[0, "tick_volume"] == first["tick_volume"].sum()
    assert h1.loc[0, "ts_close"] == ts("2025-01-06 01:00")


def test_last_bucket_is_incomplete_until_it_closes() -> None:
    m1 = make_bars(datetime(2025, 1, 6, tzinfo=UTC), datetime(2025, 1, 6, 1, 30, tzinfo=UTC))
    h1 = resample(m1, Timeframe.H1)
    assert h1["complete"].tolist() == [True, False]
    as_of = resample(m1, Timeframe.H1, as_of=datetime(2025, 1, 6, 0, 45, tzinfo=UTC))
    assert len(as_of) == 1 and not as_of.loc[0, "complete"]
    assert as_of.loc[0, "close"] == m1.loc[44, "close"]  # nothing after 00:45 was used


@pytest.mark.parametrize(
    ("day", "open_utc"),
    [
        ("2025-03-05", "2025-03-04 22:00"),  # US winter: 17:00 New York = 22:00 UTC
        ("2025-03-12", "2025-03-11 21:00"),  # US summer time started 9 March
        ("2025-10-29", "2025-10-28 21:00"),  # Europe changed back 26 Oct, US still on summer time
        ("2025-11-05", "2025-11-04 22:00"),  # US back to winter time 2 Nov
    ],
)
def test_ny_close_daily_bars_follow_new_york_dst(day: str, open_utc: str) -> None:
    start = ts(day) - pd.Timedelta(days=2)
    h1 = make_bars(start.to_pydatetime(), (start + pd.Timedelta(days=4)).to_pydatetime(), Timeframe.H1)
    d1 = resample(h1, Timeframe.D1, "ny_close")
    row = d1[d1["ts_open"] == ts(open_utc)]
    assert len(row) == 1
    assert row["ts_close"].iloc[0] - row["ts_open"].iloc[0] == pd.Timedelta(hours=24)


def test_dst_change_day_is_23_hours_long() -> None:
    h1 = make_bars(datetime(2025, 3, 6, tzinfo=UTC), datetime(2025, 3, 12, tzinfo=UTC), Timeframe.H1)
    d1 = resample(h1, Timeframe.D1, "ny_close")
    lengths = (d1["ts_close"] - d1["ts_open"]).value_counts()
    assert lengths[pd.Timedelta(hours=23)] == 1  # Sunday 9 March, when New York moved its clocks


def test_crypto_days_start_at_midnight_utc() -> None:
    h1 = make_bars(datetime(2025, 3, 8, tzinfo=UTC), datetime(2025, 3, 11, tzinfo=UTC), Timeframe.H1)
    d1 = resample(h1, Timeframe.D1, "utc")
    assert d1["ts_open"].tolist() == [ts("2025-03-08"), ts("2025-03-09"), ts("2025-03-10")]


def test_fx_week_starts_sunday_17_new_york() -> None:
    h1 = make_bars(
        datetime(2025, 6, 1, tzinfo=UTC), datetime(2025, 6, 20, tzinfo=UTC), Timeframe.H1, fx_hours=True
    )
    w1 = resample(h1, Timeframe.W1, "ny_close", as_of=datetime(2025, 6, 30, tzinfo=UTC))
    assert w1["ts_open"].iloc[1] == ts("2025-06-08 21:00")  # Sunday 17:00 New York (summer)
    assert w1["ts_close"].iloc[1] == ts("2025-06-15 21:00")


def test_fixed_offset_anchor() -> None:
    h1 = make_bars(datetime(2025, 1, 6, tzinfo=UTC), datetime(2025, 1, 8, tzinfo=UTC), Timeframe.H1)
    d1 = resample(h1, Timeframe.D1, timedelta(hours=2))
    assert d1["ts_open"].iloc[1] == ts("2025-01-06 22:00")


def test_align_mtf_only_uses_closed_higher_bars() -> None:
    m15 = make_bars(datetime(2025, 1, 6, tzinfo=UTC), datetime(2025, 1, 6, 10, tzinfo=UTC), Timeframe.M15)
    h4 = resample(m15, Timeframe.H4, as_of=datetime(2025, 1, 6, 10, tzinfo=UTC))
    joined = align_mtf(m15, h4, "H4")
    for row in joined.itertuples():
        if pd.notna(row.H4_ts_close):
            assert row.H4_ts_close <= row.ts_close
    # the 03:45-04:00 bar closes exactly when the first H4 bar closes, so it may see it
    at_four = joined[joined["ts_close"] == ts("2025-01-06 04:00")]
    assert at_four["H4_ts_close"].iloc[0] == ts("2025-01-06 04:00")
    before = joined[joined["ts_close"] == ts("2025-01-06 03:45")]
    assert pd.isna(before["H4_close"].iloc[0])
    # the forming 08:00-12:00 bar is never attached
    assert joined["H4_ts_close"].max() == ts("2025-01-06 08:00")


@pytest.mark.parametrize(
    ("target", "anchor"), [(Timeframe.H1, "utc"), (Timeframe.H4, "ny_close"), (Timeframe.D1, "ny_close")]
)
def test_live_replay_equals_point_in_time_history(target: Timeframe, anchor: str) -> None:
    """Lookahead test: replaying finer bars one by one emits exactly the bars that ``resample(as_of=t)``
    reports as complete at every t."""
    m15 = make_bars(
        datetime(2025, 3, 6, tzinfo=UTC), datetime(2025, 3, 12, tzinfo=UTC), Timeframe.M15, fx_hours=True
    )
    live = IncrementalResampler(target, anchor)  # type: ignore[arg-type]
    emitted: list[pd.DataFrame] = []
    for i, row in enumerate(m15.to_dict("records")):
        out = live.push(row)
        if out is not None:
            emitted.append(out)
        if i % 61 == 0:
            t = row["ts_close"].to_pydatetime()
            hist = resample(m15, target, anchor, as_of=t)  # type: ignore[arg-type]
            hist = hist[hist["complete"]].reset_index(drop=True)
            seen = pd.concat(emitted, ignore_index=True) if emitted else hist.iloc[0:0]
            # live may lag by the one bucket that only closes when the next bucket starts (weekend gap)
            n = min(len(hist), len(seen))
            assert len(hist) - len(seen) in (0, 1)
            cols = ["ts_open", "ts_close", "open", "high", "low", "close"]
            pd.testing.assert_frame_equal(hist[cols].iloc[:n], seen[cols].iloc[:n], check_dtype=False)
