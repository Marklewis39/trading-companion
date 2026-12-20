"""Real downloads (public data, no keys). Run:  pytest --run-network tests/data/test_data_live.py
The stitch test also needs the MT5 terminal:  add --run-mt5."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from app.data import (
    BarStore,
    BinanceVisionSource,
    ConnectorSource,
    DatasetKey,
    DukascopySource,
    MarketDataService,
)
from app.domain import Timeframe

pytestmark = pytest.mark.network


async def test_dukascopy_minutes_and_hours() -> None:
    src = DukascopySource()
    m1 = await src.fetch(
        "EURUSD", Timeframe.M1, datetime(2025, 6, 3, tzinfo=UTC), datetime(2025, 6, 4, tzinfo=UTC)
    )
    assert 1300 < len(m1) <= 1440
    assert m1["close"].between(1.0, 1.3).all()
    h1 = await src.fetch(
        "XAUUSD", Timeframe.H1, datetime(2025, 6, 1, tzinfo=UTC), datetime(2025, 7, 1, tzinfo=UTC)
    )
    assert 450 < len(h1) < 600
    assert h1["close"].between(3000, 3600).all()
    # the hourly file agrees with minutes built up to the hour (same source, same UTC clock)
    m1x = await src.fetch(
        "XAUUSD", Timeframe.M1, datetime(2025, 6, 3, tzinfo=UTC), datetime(2025, 6, 4, tzinfo=UTC)
    )
    hour = h1[h1["ts_open"] == pd.Timestamp("2025-06-03 14:00", tz="UTC")].iloc[0]
    mins = m1x[(m1x["ts_open"] >= hour["ts_open"]) & (m1x["ts_open"] < hour["ts_close"])]
    assert hour["high"] == pytest.approx(mins["high"].max()) and hour["low"] == pytest.approx(
        mins["low"].min()
    )


async def test_binance_vision_klines() -> None:
    df = await BinanceVisionSource().fetch(
        "BTC/USDT", Timeframe.H1, datetime(2025, 1, 1, tzinfo=UTC), datetime(2025, 2, 1, tzinfo=UTC)
    )
    assert len(df) == 31 * 24
    assert df["ts_open"].iloc[0] == pd.Timestamp("2025-01-01", tz="UTC")
    assert (df["ts_close"] - df["ts_open"] == pd.Timedelta(hours=1)).all()


@pytest.mark.parametrize(
    ("source", "symbol"), [("dukascopy", "XAUUSD"), ("dukascopy", "EURUSD"), ("binance_vision", "BTC/USDT")]
)
async def test_five_years_h1_download_is_complete_and_resumable(
    tmp_path: Path, source: str, symbol: str
) -> None:
    """Acceptance: 5 years of H1 XAUUSD + EURUSD + BTCUSDT."""
    svc = MarketDataService(
        BarStore(tmp_path), {"dukascopy": DukascopySource(), "binance_vision": BinanceVisionSource()}
    )
    start = datetime.now(UTC) - timedelta(days=5 * 365)
    res = await svc.sync(source, symbol, Timeframe.H1, start)
    assert res.ok, res.error
    n = len(svc.store.read(DatasetKey(source, symbol, Timeframe.H1)))
    expected = 5 * 365 * 24 * (1 if source == "binance_vision" else 5 / 7)
    assert n > expected * 0.93, (symbol, n)
    again = await svc.sync(source, symbol, Timeframe.H1, start)  # resume: nothing left to fetch
    assert again.ok and again.new_rows < 50
    assert res.coverage and min(res.coverage.values()) > 90, (symbol, res.coverage)


@pytest.mark.mt5
async def test_broker_vs_dukascopy_stitch(tmp_path: Path) -> None:
    """Acceptance: broker EURUSD extended with Dukascopy, overlap statistics reported."""
    from app.connectors.mt5 import Mt5Connector

    mt5 = Mt5Connector()
    await mt5.connect()
    try:
        svc = MarketDataService(
            BarStore(tmp_path), {"mt5": ConnectorSource("mt5", mt5), "dukascopy": DukascopySource()}
        )
        end = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        broker = await svc.sync("mt5", "EURUSD", Timeframe.H1, end - timedelta(days=60), end)
        assert broker.ok and broker.new_rows > 500, broker.error
        outside = await svc.sync("dukascopy", "EURUSD", Timeframe.H1, end - timedelta(days=400), end)
        if not outside.ok:
            pytest.skip(f"Dukascopy not answering: {outside.error}")
        report = svc.stitch("mt5", "dukascopy", "EURUSD", Timeframe.H1)
        assert report.overlap_bars > 500
        assert report.median_abs_close_diff is not None and report.median_abs_close_diff < 0.0005
        print("\n", report.model_dump_json(indent=1))
    finally:
        await mt5.disconnect()
