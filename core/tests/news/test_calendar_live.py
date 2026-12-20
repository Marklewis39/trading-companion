"""Reads the real MT5 calendar export, if the user has run the TC_CalendarExport script.
Run:  pytest --run-mt5 tests/news/test_calendar_live.py"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.news import Mt5CalendarFile, Tier
from app.news.sources import common_files_dir

pytestmark = pytest.mark.mt5


def test_real_mt5_export_is_readable() -> None:
    path = common_files_dir() / "tc_calendar.csv"
    if not path.exists():
        pytest.skip("run the TC_CalendarExport script in MT5 first (bridges/mt5/README.md)")
    events = sorted(Mt5CalendarFile(path).read(), key=lambda e: e.time_utc)
    assert len(events) > 1000
    assert events[-1].time_utc > datetime.now(UTC), "no upcoming events: run the export again"
    nfp = [
        e
        for e in events
        if e.currency == "USD" and "nonfarm payrolls" in e.title.lower() and e.actual is not None
    ]
    assert nfp, "no released NFP found"
    assert all(e.tier is Tier.ONE for e in nfp)
    # NFP is released at 08:30 New York time: 12:30 or 13:30 UTC depending on US daylight saving
    assert {(e.time_utc.hour, e.time_utc.minute) for e in nfp[-24:]} <= {(12, 30), (13, 30)}
    assert all(-25000 < (e.actual or 0) < 25000 for e in nfp)  # thousands of jobs (Apr 2020: -20,500)
