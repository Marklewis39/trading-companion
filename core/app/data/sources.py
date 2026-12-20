"""History sources. Each is stored as its own ``source`` partition and never silently mixed with another.

- ``ConnectorSource``: any connected platform (``mt5`` = the user's broker, primary for CFDs; ``ccxt`` crypto).
- ``DukascopySource``: free BID M1/H1 candles for FX, metals, index CFDs and oil, from ~2003, in UTC.
- ``BinanceVisionSource``: Binance's public bulk klines (spot and USDT perpetuals) and funding rates.
- ``read_histdata_csv``: import files downloaded by hand from HistData.com (fixed EST = UTC−5).

Every install downloads with the user's own access; the app never bundles or redistributes vendor data.
No yfinance (personal-use terms).
"""

from __future__ import annotations

import asyncio
import io
import lzma
import struct
import urllib.error
import urllib.request
import zipfile
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Protocol

import pandas as pd

from app.connectors.base import Connector
from app.domain import Timeframe

from .frames import bars_to_frame, empty_frame, normalize

Fetch = Callable[[str], Awaitable[bytes | None]]
"""Downloads a URL; returns None for 'no such file' (404)."""


class HistorySource(Protocol):
    name: str

    def chunk(self, timeframe: Timeframe) -> timedelta:
        """Window size for resumable downloads."""
        ...

    def supports(self, timeframe: Timeframe) -> bool: ...

    async def fetch(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> pd.DataFrame:
        """Completed bars with start <= ts_open < end, UTC."""
        ...


class SourceUnavailable(Exception):
    """The source kept failing (server busy, offline). Already-saved windows are kept; rerun to resume."""


def make_http_fetch(
    *,
    retries: int = 6,
    timeout: float = 30.0,
    min_interval: float = 0.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> Fetch:
    """Plain HTTPS GET, patient with busy servers and shaky connections: backs off on 5xx/429 and network
    errors (2, 4, 8 … s, or the server's Retry-After), and spaces requests ``min_interval`` seconds apart."""
    lock = asyncio.Lock()
    last = [0.0]

    def get(url: str) -> bytes | None:
        req = urllib.request.Request(url, headers={"User-Agent": "TradingCompanion/0.1 (personal use)"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return bytes(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    async def pace() -> None:
        if min_interval <= 0:
            return
        async with lock:
            loop = asyncio.get_running_loop()
            wait = last[0] + min_interval - loop.time()
            if wait > 0:
                await sleep(wait)
            last[0] = loop.time()

    async def fetch(url: str) -> bytes | None:
        delay = 2.0
        for attempt in range(retries):
            await pace()
            try:
                return await asyncio.to_thread(get, url)
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ConnectionError) as e:
                code = getattr(e, "code", None)
                if code is not None and code < 500 and code != 429:
                    raise SourceUnavailable(f"{url}: HTTP {code}") from e
                if attempt == retries - 1:
                    raise SourceUnavailable(f"{url}: {e}") from e
                retry_after = _retry_after(e)
                await sleep(retry_after if retry_after is not None else delay)
                delay = min(delay * 2, 60.0)
        return None  # pragma: no cover

    return fetch


def _retry_after(e: Exception) -> float | None:
    headers = getattr(e, "headers", None)
    value = headers.get("Retry-After") if headers is not None else None
    try:
        return min(float(value), 120.0) if value is not None else None
    except ValueError:
        return None


# ---------------------------------------------------------------- connected platforms


class ConnectorSource:
    """History through a connected platform (MT5 broker, crypto exchange via ccxt)."""

    def __init__(self, name: str, connector: Connector) -> None:
        self.name = name
        self.connector = connector

    def supports(self, timeframe: Timeframe) -> bool:
        return True

    def chunk(self, timeframe: Timeframe) -> timedelta:
        return timeframe.delta * 20_000

    async def fetch(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> pd.DataFrame:
        return bars_to_frame(await self.connector.get_bars(symbol, timeframe, start, end))


# ---------------------------------------------------------------- Dukascopy

DUKASCOPY_SYMBOLS = {
    "US30": "USA30IDXUSD",
    "NAS100": "USATECHIDXUSD",
    "US500": "USA500IDXUSD",
    "GER40": "DEUIDXEUR",
    "UK100": "GBRIDXGBP",
    "JP225": "JPNIDXJPY",
    "USOIL": "LIGHTCMDUSD",
    "UKOIL": "BRENTCMDUSD",
}


def dukascopy_scale(instrument: str) -> int:
    """Prices are stored as integers: 5 decimals for most FX, 3 for JPY pairs, metals, indices and oil."""
    if "JPY" in instrument[3:6] or instrument.startswith(("XAU", "XAG", "XPT", "XPD")):
        return 1000
    if instrument.endswith(("IDXUSD", "IDXEUR", "IDXGBP", "IDXJPY", "CMDUSD")):
        return 1000
    return 100_000


class DukascopySource:
    name = "dukascopy"
    BASE = "https://datafeed.dukascopy.com/datafeed"

    def __init__(self, fetch: Fetch | None = None, *, concurrency: int = 2, side: str = "BID") -> None:
        # Dukascopy answers 429/503 to impatient clients: two at a time, at most ~4 requests a second
        self._fetch = fetch or make_http_fetch(min_interval=0.25)
        self._sem = asyncio.Semaphore(concurrency)
        self.side = side

    def supports(self, timeframe: Timeframe) -> bool:
        return timeframe in (Timeframe.M1, Timeframe.H1)

    def chunk(self, timeframe: Timeframe) -> timedelta:
        return timedelta(days=7) if timeframe is Timeframe.M1 else timedelta(days=92)

    @staticmethod
    def instrument(symbol: str) -> str:
        return DUKASCOPY_SYMBOLS.get(symbol, symbol.replace("/", "").upper())

    async def fetch(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> pd.DataFrame:
        if not self.supports(timeframe):
            raise ValueError("Dukascopy gives M1 and H1; build other timeframes by resampling")
        inst = self.instrument(symbol)
        today = datetime.now(UTC).date()
        files: list[tuple[str, datetime, int]] = []
        if timeframe is Timeframe.M1:
            d = start.astimezone(UTC).date()
            while d <= (end - timedelta(microseconds=1)).astimezone(UTC).date() and d < today:
                files.append(
                    (
                        f"{self.BASE}/{inst}/{d.year}/{d.month - 1:02d}/{d.day:02d}/{self.side}_candles_min_1.bi5",
                        _midnight(d),
                        60,
                    )
                )
                d += timedelta(days=1)
        else:
            y, m = start.year, start.month
            while (y, m) <= (end.year, end.month) and date(y, m, 1) < today.replace(day=1):
                files.append(
                    (
                        f"{self.BASE}/{inst}/{y}/{m - 1:02d}/{self.side}_candles_hour_1.bi5",
                        _midnight(date(y, m, 1)),
                        3600,
                    )
                )
                y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        parts = await asyncio.gather(*(self._file(url, origin, step, inst) for url, origin, step in files))
        frames = [p for p in parts if not p.empty]
        if not frames:
            return empty_frame()
        df = normalize(pd.concat(frames, ignore_index=True))
        return df[(df["ts_open"] >= pd.Timestamp(start)) & (df["ts_open"] < pd.Timestamp(end))].reset_index(
            drop=True
        )

    async def _file(self, url: str, origin: datetime, step: int, inst: str) -> pd.DataFrame:
        async with self._sem:
            raw = await self._fetch(url)
        if not raw:
            return empty_frame()
        return parse_dukascopy_candles(lzma.decompress(raw), origin, step, dukascopy_scale(inst))


def _midnight(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=UTC)


def parse_dukascopy_candles(raw: bytes, origin: datetime, step: int, scale: int) -> pd.DataFrame:
    """24-byte big-endian records: seconds from file start, open, close, low, high (int), volume (float).
    Minutes with zero volume are Dukascopy's filler for a closed market and are dropped."""
    n = len(raw) // 24
    if n == 0:
        return empty_frame()
    recs = struct.iter_unpack(">5if", raw[: n * 24])
    rows = [r for r in recs if r[5] > 0]
    if not rows:
        return empty_frame()
    df = pd.DataFrame(rows, columns=["t", "open", "close", "low", "high", "volume"])
    ts = pd.Timestamp(origin) + pd.to_timedelta(df["t"], unit="s")
    out = pd.DataFrame(
        {
            "ts_open": ts,
            "ts_close": ts + pd.Timedelta(seconds=step),
            "open": df["open"] / scale,
            "high": df["high"] / scale,
            "low": df["low"] / scale,
            "close": df["close"] / scale,
            "real_volume": df["volume"].astype("float64"),
        }
    )
    return normalize(out)


# ---------------------------------------------------------------- Binance public data

_BINANCE_TF = {
    Timeframe.M1: "1m",
    Timeframe.M5: "5m",
    Timeframe.M15: "15m",
    Timeframe.M30: "30m",
    Timeframe.H1: "1h",
    Timeframe.H4: "4h",
    Timeframe.D1: "1d",
    Timeframe.W1: "1w",
}


class BinanceVisionSource:
    """data.binance.vision bulk files: monthly zips, daily zips for the current month. UTC throughout."""

    name = "binance_vision"
    BASE = "https://data.binance.vision/data"

    def __init__(self, fetch: Fetch | None = None, *, concurrency: int = 4) -> None:
        self._fetch = fetch or make_http_fetch()
        self._sem = asyncio.Semaphore(concurrency)

    def supports(self, timeframe: Timeframe) -> bool:
        return timeframe in _BINANCE_TF

    def chunk(self, timeframe: Timeframe) -> timedelta:
        return timedelta(days=31) if timeframe is Timeframe.M1 else timedelta(days=366)

    @staticmethod
    def market(symbol: str) -> tuple[str, str]:
        """'BTC/USDT' → ('spot', 'BTCUSDT'); 'BTC/USDT:USDT' → ('futures/um', 'BTCUSDT')."""
        base_quote, _, settle = symbol.partition(":")
        return ("futures/um" if settle else "spot"), base_quote.replace("/", "").upper()

    async def fetch(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> pd.DataFrame:
        kind, sym = self.market(symbol)
        tf = _BINANCE_TF[timeframe]
        today = datetime.now(UTC).date()
        month_start = today.replace(day=1)
        urls: list[str] = []
        y, m = start.year, start.month
        while (y, m) <= (end.year, end.month):
            if date(y, m, 1) < month_start:
                urls.append(f"{self.BASE}/{kind}/monthly/klines/{sym}/{tf}/{sym}-{tf}-{y}-{m:02d}.zip")
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        d = max(month_start, start.astimezone(UTC).date())
        while d < today and d <= end.astimezone(UTC).date():
            urls.append(f"{self.BASE}/{kind}/daily/klines/{sym}/{tf}/{sym}-{tf}-{d.isoformat()}.zip")
            d += timedelta(days=1)
        parts = await asyncio.gather(*(self._klines(u) for u in urls))
        frames = [p for p in parts if not p.empty]
        if not frames:
            return empty_frame()
        df = normalize(pd.concat(frames, ignore_index=True)).drop_duplicates("ts_open")
        now = pd.Timestamp(datetime.now(UTC))
        keep = (
            (df["ts_open"] >= pd.Timestamp(start))
            & (df["ts_open"] < pd.Timestamp(end))
            & (df["ts_close"] <= now)
        )
        return df[keep].reset_index(drop=True)

    async def _klines(self, url: str) -> pd.DataFrame:
        async with self._sem:
            raw = await self._fetch(url)
        return parse_binance_klines(_unzip(raw)) if raw else empty_frame()

    async def funding_rates(self, symbol: str, start: datetime, end: datetime) -> pd.DataFrame:
        """Columns: ts (UTC), interval_hours, rate. USDT perpetuals only."""
        _, sym = self.market(symbol)
        frames = []
        y, m = start.year, start.month
        while (y, m) <= (end.year, end.month):
            raw = await self._fetch(
                f"{self.BASE}/futures/um/monthly/fundingRate/{sym}/{sym}-fundingRate-{y}-{m:02d}.zip"
            )
            if raw:
                f = pd.read_csv(io.StringIO(_unzip(raw)))
                frames.append(
                    pd.DataFrame(
                        {
                            "ts": _epoch(f["calc_time"]),
                            "interval_hours": f["funding_interval_hours"].astype("int64"),
                            "rate": f["last_funding_rate"].astype("float64"),
                        }
                    )
                )
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        if not frames:
            return pd.DataFrame(columns=["ts", "interval_hours", "rate"])
        out = pd.concat(frames, ignore_index=True)
        return out[(out["ts"] >= pd.Timestamp(start)) & (out["ts"] < pd.Timestamp(end))].reset_index(
            drop=True
        )


def _unzip(raw: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        return z.read(z.namelist()[0]).decode()


def _epoch(values: pd.Series) -> pd.Series:
    """Binance timestamps are milliseconds, except spot files from 2025 on, which use microseconds."""
    v = values.astype("int64")
    us = v > 10**14
    ms = v.where(~us, v // 1000)
    return pd.to_datetime(ms, unit="ms", utc=True)


def parse_binance_klines(text: str) -> pd.DataFrame:
    if not text.strip():
        return empty_frame()
    first = text.split("\n", 1)[0]
    has_header = not first[:1].isdigit()
    cols = [
        "open_time",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "close_time",
        "quote_volume",
        "count",
        "tb",
        "tbq",
        "ignore",
    ]
    f = pd.read_csv(io.StringIO(text), header=0 if has_header else None, names=None if has_header else cols)
    f.columns = cols[: len(f.columns)]
    ts_open = _epoch(f["open_time"])
    ts_close = _epoch(f["close_time"]) + pd.Timedelta(milliseconds=1)
    return normalize(
        pd.DataFrame(
            {
                "ts_open": ts_open,
                "ts_close": ts_close.dt.round("1s"),
                "open": f["open"],
                "high": f["high"],
                "low": f["low"],
                "close": f["close"],
                "tick_volume": f["count"].astype("int64"),
                "real_volume": f["volume"],
            }
        )
    )


# ---------------------------------------------------------------- HistData.com (manual downloads)


def read_histdata_csv(path: Path) -> pd.DataFrame:
    """HistData 'Generic ASCII' M1 file: ``20240102 170000;open;high;low;close;volume`` in fixed EST (UTC−5,
    no daylight saving)."""
    f = pd.read_csv(path, sep=";", header=None, names=["t", "open", "high", "low", "close", "volume"])
    ts = pd.to_datetime(f["t"], format="%Y%m%d %H%M%S") + pd.Timedelta(hours=5)
    ts = ts.dt.tz_localize("UTC")
    return normalize(
        pd.DataFrame(
            {
                "ts_open": ts,
                "ts_close": ts + pd.Timedelta(minutes=1),
                "open": f["open"],
                "high": f["high"],
                "low": f["low"],
                "close": f["close"],
            }
        )
    )
