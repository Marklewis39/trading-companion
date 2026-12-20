from __future__ import annotations

import io
import lzma
import struct
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from app.data import BinanceVisionSource, DukascopySource, read_histdata_csv
from app.data.sources import dukascopy_scale, parse_binance_klines
from app.domain import Timeframe


def bi5(records: list[tuple[int, int, int, int, int, float]]) -> bytes:
    return lzma.compress(b"".join(struct.pack(">5if", *r) for r in records))


class Recorder:
    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.asked: list[str] = []

    async def __call__(self, url: str) -> bytes | None:
        self.asked.append(url)
        return self.files.get(url)


async def test_dukascopy_m1_day_files() -> None:
    url = (
        "https://datafeed.dukascopy.com/datafeed/EURUSD/2024/00/02/BID_candles_min_1.bi5"  # month is 0-based
    )
    fetch = Recorder(
        {
            url: bi5(
                [
                    (0, 110366, 110374, 110366, 110376, 102.4),  # time, open, close, low, high, volume
                    (60, 110371, 110375, 110368, 110375, 74.5),
                    (120, 110375, 110375, 110375, 110375, 0.0),  # zero volume = filler, dropped
                ]
            )
        }
    )
    src = DukascopySource(fetch)
    df = await src.fetch(
        "EURUSD", Timeframe.M1, datetime(2024, 1, 2, tzinfo=UTC), datetime(2024, 1, 3, tzinfo=UTC)
    )
    assert fetch.asked == [url]
    assert len(df) == 2
    first = df.iloc[0]
    assert first["ts_open"] == pd.Timestamp("2024-01-02 00:00", tz="UTC")
    assert (first["open"], first["high"], first["low"], first["close"]) == (
        1.10366,
        1.10376,
        1.10366,
        1.10374,
    )
    assert df.iloc[1]["ts_close"] == pd.Timestamp("2024-01-02 00:02", tz="UTC")


async def test_dukascopy_h1_month_files_and_symbol_map() -> None:
    fetch = Recorder({})
    src = DukascopySource(fetch)
    await src.fetch(
        "US30", Timeframe.H1, datetime(2024, 11, 20, tzinfo=UTC), datetime(2025, 1, 5, tzinfo=UTC)
    )
    assert [u.rsplit("/datafeed/", 1)[1] for u in fetch.asked] == [
        "USA30IDXUSD/2024/10/BID_candles_hour_1.bi5",
        "USA30IDXUSD/2024/11/BID_candles_hour_1.bi5",
        "USA30IDXUSD/2025/00/BID_candles_hour_1.bi5",
    ]


def test_dukascopy_price_scales() -> None:
    assert dukascopy_scale("EURUSD") == 100_000
    assert dukascopy_scale("USDJPY") == 1000
    assert dukascopy_scale("XAUUSD") == 1000
    assert dukascopy_scale("USA30IDXUSD") == 1000


def zipped(name: str, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, text)
    return buf.getvalue()


def test_binance_klines_ms_and_microseconds() -> None:
    spot_2025 = "1735689600000000,93576.0,94509.42,93489.03,94401.14,755.99,1735693199999999,71068810.5,93525,421.0,39596777.7,0\n"
    futures = (
        "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore\n"
        "1704067200000,42314.0,42603.2,42289.6,42503.5,8459.477,1704070799999,359196345.0,88278,4687.9,199033806.8,0\n"
    )
    a = parse_binance_klines(spot_2025)
    b = parse_binance_klines(futures)
    assert a["ts_open"].iloc[0] == pd.Timestamp("2025-01-01", tz="UTC")
    assert a["ts_close"].iloc[0] == pd.Timestamp("2025-01-01 01:00", tz="UTC")
    assert b["ts_open"].iloc[0] == pd.Timestamp("2024-01-01", tz="UTC")
    assert b["tick_volume"].iloc[0] == 88278 and b["real_volume"].iloc[0] == 8459.477


async def test_binance_vision_urls() -> None:
    fetch = Recorder({})
    src = BinanceVisionSource(fetch)
    await src.fetch(
        "BTC/USDT:USDT", Timeframe.H1, datetime(2024, 12, 1, tzinfo=UTC), datetime(2025, 2, 1, tzinfo=UTC)
    )
    tails = [u.rsplit("/data/", 1)[1] for u in fetch.asked]
    assert tails[0] == "futures/um/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2024-12.zip"
    assert "futures/um/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2025-02.zip" in tails
    assert BinanceVisionSource.market("ETH/USDT") == ("spot", "ETHUSDT")


async def test_binance_funding_rates() -> None:
    url = "https://data.binance.vision/data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2024-01.zip"
    text = "calc_time,funding_interval_hours,last_funding_rate\n1704067200000,8,0.00037409\n1704096000000,8,0.00027213\n"
    src = BinanceVisionSource(Recorder({url: zipped("f.csv", text)}))
    f = await src.funding_rates(
        "BTC/USDT:USDT", datetime(2024, 1, 1, tzinfo=UTC), datetime(2024, 2, 1, tzinfo=UTC)
    )
    assert len(f) == 2 and f["rate"].iloc[0] == 0.00037409 and f["interval_hours"].iloc[0] == 8


def test_histdata_is_fixed_est(tmp_path: Path) -> None:
    p = tmp_path / "DAT_ASCII_EURUSD_M1_2024.csv"
    p.write_text("20240702 120000;1.07500;1.07510;1.07490;1.07505;0\n")
    df = read_histdata_csv(p)
    assert df["ts_open"].iloc[0] == pd.Timestamp("2024-07-02 17:00", tz="UTC")  # EST all year, even in July
