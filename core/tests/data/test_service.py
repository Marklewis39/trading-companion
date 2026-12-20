from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from app.data import BarClosed, BarStore, DatasetKey, IssueKind, MarketDataService, Tick
from app.data.resample import resample
from app.data.sources import SourceUnavailable
from app.domain import Quote, Timeframe
from tests.data.helpers import make_bars

NOW = datetime(2025, 3, 14, 12, tzinfo=UTC)
FULL = make_bars(datetime(2025, 1, 1, tzinfo=UTC), NOW, Timeframe.H1, fx_hours=True)


class FakeSource:
    name = "fake"

    def __init__(self, data: pd.DataFrame = FULL) -> None:
        self.data = data
        self.calls: list[tuple[datetime, datetime]] = []
        self.fail_after: int | None = None
        self.holes: list[tuple[datetime, datetime]] = []

    def supports(self, timeframe: Timeframe) -> bool:
        return True

    def chunk(self, timeframe: Timeframe) -> timedelta:
        return timedelta(days=10)

    async def fetch(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> pd.DataFrame:
        if self.fail_after is not None and len(self.calls) >= self.fail_after:
            raise SourceUnavailable("HTTP 503")
        self.calls.append((start, end))
        d = self.data
        out = d[(d["ts_open"] >= pd.Timestamp(start)) & (d["ts_open"] < pd.Timestamp(end))]
        for a, b in self.holes:
            out = out[(out["ts_open"] < pd.Timestamp(a)) | (out["ts_open"] >= pd.Timestamp(b))]
        return out.reset_index(drop=True)


def service(tmp_path: Path, src: FakeSource) -> MarketDataService:
    return MarketDataService(BarStore(tmp_path), {"fake": src}, now=lambda: NOW)


KEY = DatasetKey("fake", "EURUSD", Timeframe.H1)


async def test_sync_downloads_in_windows_and_checks_quality(tmp_path: Path) -> None:
    src = FakeSource()
    svc = service(tmp_path, src)
    res = await svc.sync("fake", "EURUSD", Timeframe.H1, datetime(2025, 1, 1, tzinfo=UTC))
    assert res.ok and res.new_rows == len(FULL) and res.windows == 8
    assert res.issues == []
    assert svc.store.read(KEY).equals(FULL)
    # nothing missing: a second sync asks only for the latest window
    res2 = await svc.sync("fake", "EURUSD", Timeframe.H1, datetime(2025, 1, 1, tzinfo=UTC))
    assert res2.new_rows == 0 and res2.windows <= 1


async def test_interrupted_download_resumes_without_holes(tmp_path: Path) -> None:
    src = FakeSource()
    svc = service(tmp_path, src)
    await svc.sync("fake", "EURUSD", Timeframe.H1, datetime(2025, 2, 15, tzinfo=UTC))
    src.fail_after = len(src.calls) + 2  # older history: fails after two windows
    res = await svc.sync("fake", "EURUSD", Timeframe.H1, datetime(2025, 1, 1, tzinfo=UTC))
    assert not res.ok and "try again later" in (res.error or "")
    stored = svc.store.read(KEY)
    assert not any(i.kind is IssueKind.GAP for i in res.issues)  # newest-first: what is stored is contiguous
    assert stored["ts_open"].min() > pd.Timestamp("2025-01-02", tz="UTC")
    src.fail_after = None
    res = await svc.sync("fake", "EURUSD", Timeframe.H1, datetime(2025, 1, 1, tzinfo=UTC))
    assert res.ok and svc.store.read(KEY).equals(FULL)


async def test_gaps_are_repaired_or_reported(tmp_path: Path) -> None:
    src = FakeSource()
    hole = (datetime(2025, 2, 5, 3, tzinfo=UTC), datetime(2025, 2, 5, 6, tzinfo=UTC))
    src.holes = [hole]
    svc = service(tmp_path, src)
    res = await svc.sync("fake", "EURUSD", Timeframe.H1, datetime(2025, 2, 1, tzinfo=UTC), repair=False)
    gap = next(i for i in res.issues if i.kind is IssueKind.GAP)
    assert gap.count == 3
    assert any(i.kind is IssueKind.GAP for i in svc.health())
    src.holes = []  # the source has the bars the second time
    res = await svc.sync("fake", "EURUSD", Timeframe.H1, datetime(2025, 2, 1, tzinfo=UTC))
    assert not any(i.kind is IssueKind.GAP for i in res.issues)


async def test_history_start_is_remembered(tmp_path: Path) -> None:
    src = FakeSource(FULL[FULL["ts_open"] >= pd.Timestamp("2025-02-20", tz="UTC")])
    svc = service(tmp_path, src)
    await svc.sync("fake", "EURUSD", Timeframe.H1, datetime(2025, 2, 25, tzinfo=UTC))
    await svc.sync("fake", "EURUSD", Timeframe.H1, datetime(2024, 1, 1, tzinfo=UTC))
    asked = len(src.calls)
    await svc.sync("fake", "EURUSD", Timeframe.H1, datetime(2024, 1, 1, tzinfo=UTC))
    assert len(src.calls) - asked <= 1  # did not walk back through 2024 again


async def test_get_bars_point_in_time(tmp_path: Path) -> None:
    svc = service(tmp_path, FakeSource())
    await svc.sync("fake", "EURUSD", Timeframe.H1, datetime(2025, 3, 1, tzinfo=UTC))
    t = datetime(2025, 3, 12, 10, 30, tzinfo=UTC)
    bars = svc.get_bars("EURUSD", Timeframe.H1, source="fake", n=5, as_of=t)
    assert len(bars) == 5 and bars["ts_close"].iloc[-1] == pd.Timestamp("2025-03-12 10:00", tz="UTC")
    h4 = svc.get_bars("EURUSD", Timeframe.H4, source="fake", n=3, as_of=t)
    assert (h4["ts_close"] <= pd.Timestamp(t)).all() and h4["complete"].all()
    forming = svc.get_bars("EURUSD", Timeframe.H4, source="fake", n=1, as_of=t, include_incomplete=True)
    assert not forming["complete"].iloc[-1]
    d1 = svc.get_bars("EURUSD", Timeframe.D1, source="fake", start=datetime(2025, 3, 3, tzinfo=UTC), as_of=t)
    expected = resample(svc.store.read(KEY), Timeframe.D1, "ny_close", as_of=t)
    expected = expected[(expected["ts_open"] >= pd.Timestamp("2025-03-03", tz="UTC")) & expected["complete"]]
    assert d1["ts_open"].tolist() == expected["ts_open"].tolist()
    assert d1["ts_open"].iloc[0] == pd.Timestamp("2025-03-03 22:00", tz="UTC")  # 17:00 New York


async def test_unknown_dataset_is_empty(tmp_path: Path) -> None:
    svc = service(tmp_path, FakeSource())
    assert svc.get_bars("GBPUSD", Timeframe.H1, source="fake").empty


async def test_stitch_reports_overlap(tmp_path: Path) -> None:
    svc = service(tmp_path, FakeSource())
    broker = FULL[FULL["ts_open"] >= pd.Timestamp("2025-03-01", tz="UTC")].copy()
    other = FULL[FULL["ts_open"] < pd.Timestamp("2025-03-10", tz="UTC")].copy()
    other[["open", "high", "low", "close"]] += 0.01  # far more than the 0.00012 spread
    svc.store.write(DatasetKey("mt5", "EURUSD", Timeframe.H1), broker)
    svc.store.write(DatasetKey("dukascopy", "EURUSD", Timeframe.H1), other)
    report = svc.stitch("mt5", "dukascopy", "EURUSD", Timeframe.H1)
    assert report.overlap_bars > 100 and report.median_close_diff == pytest.approx(-0.01)
    assert report.warning is not None and "3x the typical spread" in report.warning
    stitched = svc.store.read(DatasetKey("stitched-mt5+dukascopy", "EURUSD", Timeframe.H1))
    assert len(stitched) == len(FULL)
    assert any("3x" in i.message for i in svc.health())


async def test_live_ticks_build_bars_and_are_throttled(tmp_path: Path) -> None:
    clock = [datetime(2025, 3, 12, 10, 0, 0, tzinfo=UTC)]
    svc = MarketDataService(BarStore(tmp_path), now=lambda: clock[0])
    ticks: list[Tick] = []
    bars: list[BarClosed] = []
    svc.bus.subscribe(Tick, ticks.append)
    svc.bus.subscribe(BarClosed, bars.append)
    stop = svc.record_live_bars()
    for i in range(20):  # 20 ticks in 2 seconds
        clock[0] = datetime(2025, 3, 12, 10, 0, 0, tzinfo=UTC) + timedelta(milliseconds=100 * i)
        bid = Decimal("1.0850") + Decimal(i) / 10000
        await svc.on_quote("mt5", Quote(symbol="EURUSD", ts=clock[0], bid=bid, ask=bid + Decimal("0.0001")))
    assert 6 <= len(ticks) <= 8  # at most 4 per second
    clock[0] = datetime(2025, 3, 12, 10, 1, 5, tzinfo=UTC)
    await svc.close_live_bars()
    (closed,) = bars
    assert (
        closed.bar.open == Decimal("1.0850")
        and closed.bar.close == Decimal("1.0869")
        and closed.bar.tick_volume == 20
    )
    assert svc.spreads.median("EURUSD") == Decimal("0.0001")
    assert svc.flush_live() == 1
    assert len(svc.store.read(DatasetKey("mt5", "EURUSD", Timeframe.M1))) == 1
    stop()
