from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from app.data import BarStore, DatasetKey
from app.data.store import safe_name, unsafe_name
from app.domain import Timeframe
from tests.data.helpers import make_bars

KEY = DatasetKey("dukascopy", "EURUSD", Timeframe.H1)


def test_roundtrip_across_years_and_manifest(tmp_path: Path) -> None:
    store = BarStore(tmp_path)
    df = make_bars(datetime(2024, 12, 30, tzinfo=UTC), datetime(2025, 1, 3, tzinfo=UTC), Timeframe.H1)
    assert store.write(KEY, df) == len(df)
    assert store.years(KEY) == [2024, 2025]
    back = store.read(KEY)
    pd.testing.assert_frame_equal(back, df)
    part = store.read(KEY, datetime(2025, 1, 1, tzinfo=UTC), datetime(2025, 1, 2, tzinfo=UTC))
    assert len(part) == 24 and part["ts_open"].iloc[0] == pd.Timestamp("2025-01-01", tz="UTC")
    info = store.info(KEY)
    assert len(info["partitions"]["2025"]["sha256"]) == 64
    assert store.coverage(KEY) == (datetime(2024, 12, 30, tzinfo=UTC), datetime(2025, 1, 3, tzinfo=UTC))
    assert store.datasets() == [KEY]


def test_rewrite_is_idempotent_and_newer_rows_win(tmp_path: Path) -> None:
    store = BarStore(tmp_path)
    df = make_bars(datetime(2025, 1, 6, tzinfo=UTC), datetime(2025, 1, 7, tzinfo=UTC), Timeframe.H1)
    store.write(KEY, df)
    assert store.write(KEY, df) == 0  # nothing new
    fixed = df.copy()
    fixed.loc[5, "close"] = fixed.loc[5, "high"]
    assert store.write(KEY, fixed.iloc[5:6]) == 1
    assert store.read(KEY).loc[5, "close"] == fixed.loc[5, "high"]
    assert len(store.read(KEY)) == 24


def test_forming_bars_are_never_stored(tmp_path: Path) -> None:
    store = BarStore(tmp_path)
    df = make_bars(datetime(2025, 1, 6, tzinfo=UTC), datetime(2025, 1, 6, 3, tzinfo=UTC), Timeframe.H1)
    df.loc[2, "complete"] = False
    store.write(KEY, df)
    assert len(store.read(KEY)) == 2


def test_tampering_is_detected(tmp_path: Path) -> None:
    store = BarStore(tmp_path)
    store.write(
        KEY, make_bars(datetime(2025, 1, 6, tzinfo=UTC), datetime(2025, 1, 7, tzinfo=UTC), Timeframe.H1)
    )
    assert store.verify(KEY) == []
    path = next((tmp_path / "bars").rglob("2025.parquet"))
    path.write_bytes(path.read_bytes() + b"x")
    assert store.verify(KEY) == ["2025"]


def test_manifest_survives_reopen_and_sql(tmp_path: Path) -> None:
    key = DatasetKey("binance_vision", "BTC/USDT:USDT", Timeframe.H1)
    BarStore(tmp_path).write(
        key, make_bars(datetime(2025, 1, 6, tzinfo=UTC), datetime(2025, 1, 8, tzinfo=UTC), Timeframe.H1)
    )
    store = BarStore(tmp_path)
    assert store.datasets() == [key]
    out = store.sql(
        "select count(*) as n, max(high) >= max(close) as ok from bars('binance_vision','BTC/USDT:USDT','H1')"
    )
    assert int(out["n"].iloc[0]) == 48 and bool(out["ok"].iloc[0])


def test_symbol_names_are_file_safe_and_reversible() -> None:
    for s in ["BTC/USDT:USDT", "XAUUSD.m", "US30#", "EURUSD"]:
        assert unsafe_name(safe_name(s)) == s
        assert "/" not in safe_name(s) and ":" not in safe_name(s)
