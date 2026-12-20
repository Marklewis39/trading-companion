"""Market data service: the one place that downloads, stores, checks, resamples and serves price data.

``get_bars(..., as_of=t)`` is point-in-time: it only returns bars that had CLOSED by ``t`` (higher
timeframes built from finer data included), so backtests see exactly what live trading would have seen.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pandas as pd

from app.domain import Quote, Timeframe, TradingHours

from . import quality as q
from .frames import bars_to_frame, empty_frame, normalize
from .live import BarBuilder, BarClosed, EventBus, SpreadTracker, Tick, TickThrottle
from .registry import SymbolRegistry
from .resample import Anchor, resample
from .sessions import fx_open_mask, open_mask
from .sources import HistorySource, SourceUnavailable
from .stitch import StitchReport, stitch, stitched_source_name
from .store import BarStore, DatasetKey

Progress = Callable[[str, float], None]
"""Called with (message, fraction done 0..1)."""

_ORDER = [
    Timeframe.M1,
    Timeframe.M5,
    Timeframe.M15,
    Timeframe.M30,
    Timeframe.H1,
    Timeframe.H4,
    Timeframe.D1,
    Timeframe.W1,
]
_CRYPTO_SOURCES = {"ccxt", "binance_vision"}


@dataclass
class SyncResult:
    key: DatasetKey
    new_rows: int = 0
    windows: int = 0
    issues: list[q.QualityIssue] = field(default_factory=list)
    coverage: dict[int, float] = field(default_factory=dict)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


class MarketDataService:
    def __init__(
        self,
        store: BarStore,
        sources: dict[str, HistorySource] | None = None,
        *,
        registry: SymbolRegistry | None = None,
        bus: EventBus | None = None,
        spreads: SpreadTracker | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.store = store
        self.sources: dict[str, HistorySource] = dict(sources or {})
        self.registry = registry or SymbolRegistry(now=now)
        self.bus = bus or EventBus()
        self.spreads = spreads or SpreadTracker()
        self._now = now
        self._throttle = TickThrottle(4.0)
        self._builders: dict[str, BarBuilder] = {}
        self._live_buffer: dict[DatasetKey, list[Any]] = {}

    def add_source(self, source: HistorySource) -> None:
        self.sources[source.name] = source

    # ---------------------------------------------------------------- market knowledge

    def _spec(self, source: str, symbol: str) -> Any:
        for account in self.registry.accounts():
            if account == source or account.startswith(f"{source}:"):
                spec = self.registry.spec(account, symbol)
                if spec is not None:
                    return spec
        return None

    def is_crypto(self, source: str, symbol: str) -> bool:
        spec = self._spec(source, symbol)
        if spec is not None:
            return bool(spec.trading_hours is TradingHours.ALWAYS)
        return source in _CRYPTO_SOURCES or "/" in symbol

    def anchor_for(self, source: str, symbol: str) -> Anchor:
        """Day boundary: 00:00 UTC for crypto, 17:00 New York for FX/metals/CFDs."""
        return "utc" if self.is_crypto(source, symbol) else "ny_close"

    def open_mask_for(self, source: str, symbol: str) -> q.OpenMask | None:
        spec = self._spec(source, symbol)
        if spec is not None:
            return lambda idx: open_mask(spec, idx)
        return None if self.is_crypto(source, symbol) else fx_open_mask

    # ---------------------------------------------------------------- download

    async def sync(
        self,
        source: str,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime | None = None,
        *,
        repair: bool = True,
        progress: Progress | None = None,
    ) -> SyncResult:
        """Download what is missing between ``start`` and ``end`` (default now), check it and repair gaps.
        Every window is saved as soon as it arrives, so an interrupted download resumes where it stopped."""
        src = self.sources[source]
        key = DatasetKey(source, symbol, timeframe)
        result = SyncResult(key)
        end = min(end or self._now(), self._now())
        known_start = self.store.info(key).get("history_starts")
        if known_start:
            start = max(start, datetime.fromisoformat(known_start))
        try:
            for a, b, backwards in self._missing(key, start, end):
                result.new_rows += await self._download(src, key, a, b, backwards, result, progress)
            if repair:
                result.new_rows += await self._repair(src, key, start, end, result)
        except SourceUnavailable as e:
            result.error = (
                f"{source} stopped answering ({e}). What was downloaded is saved; try again later to resume."
            )
        self._check(key, start, end, result)
        return result

    def _missing(
        self, key: DatasetKey, start: datetime, end: datetime
    ) -> list[tuple[datetime, datetime, bool]]:
        cov = self.store.coverage(key)
        if cov is None:
            return [(start, end, True)] if start < end else []
        first, last_close = cov
        out = []
        if start < first:
            out.append(
                (start, first, True)
            )  # older history: newest chunk first, so stored data stays contiguous
        if last_close < end:
            out.append((last_close, end, False))
        return out

    async def _download(
        self,
        src: HistorySource,
        key: DatasetKey,
        a: datetime,
        b: datetime,
        backwards: bool,
        result: SyncResult,
        progress: Progress | None,
    ) -> int:
        step = src.chunk(key.timeframe)
        windows: list[tuple[datetime, datetime]] = []
        t = a
        while t < b:
            windows.append((t, min(b, t + step)))
            t += step
        if backwards:
            windows.reverse()
        new = 0
        for i, (w0, w1) in enumerate(windows):
            df = await src.fetch(key.symbol, key.timeframe, w0, w1)
            result.windows += 1
            if df.empty and backwards and self.store.coverage(key) is not None:
                # nothing older exists (instrument not listed yet): remember, don't ask again
                self.store.annotate(key, "history_starts", w1.isoformat())
                break
            new += self.store.write(key, df, note=src.name)
            if progress:
                progress(f"{key}: {w0:%Y-%m-%d} → {w1:%Y-%m-%d}", (i + 1) / len(windows))
        return new

    async def _repair(
        self, src: HistorySource, key: DatasetKey, start: datetime, end: datetime, result: SyncResult
    ) -> int:
        """Ask the source once more for every gap found while the market was open."""
        df = self.store.read(key, start, end)
        new = 0
        mask = self.open_mask_for(key.source, key.symbol)
        for a, b in q.gap_windows(df, key.timeframe, mask)[:200]:
            got = await src.fetch(key.symbol, key.timeframe, a, b)
            new += self.store.write(key, got, note=f"{src.name} (repair)")
        return new

    def _check(self, key: DatasetKey, start: datetime, end: datetime, result: SyncResult) -> None:
        df = self.store.read(key, start, end)
        mask = self.open_mask_for(key.source, key.symbol)
        result.issues = q.check_bars(df, key.timeframe, str(key), open_mask=mask)
        result.coverage, low = q.coverage_by_year(df, key.timeframe, str(key), open_mask=mask)
        result.issues += low
        self.store.annotate(key, "quality", [i.model_dump(mode="json") for i in result.issues])
        self.store.annotate(key, "coverage_pct", {str(y): p for y, p in result.coverage.items()})

    # ---------------------------------------------------------------- read (point in time)

    def get_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        *,
        source: str,
        n: int | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        as_of: datetime | None = None,
        include_incomplete: bool = False,
    ) -> pd.DataFrame:
        """Bars (labelled by close time) that had closed by ``as_of`` (default: now).

        Uses the stored timeframe when there is one; otherwise builds it from the finest stored timeframe
        that divides it. ``n`` = the last n bars; ``start``/``end`` bound ``ts_open``."""
        as_of = as_of or self._now()
        key = DatasetKey(source, symbol, timeframe)
        if self.store.years(key):
            df = self.store.read(key, start, min(end, as_of) if end else as_of)
            df = df[df["ts_close"] <= pd.Timestamp(as_of)]
        else:
            base = self._finer_dataset(source, symbol, timeframe)
            if base is None:
                return empty_frame()
            # read a little earlier so the first requested bucket is built from all of its parts
            pad = timeframe.delta * (n + 2) if (n and start is None) else timeframe.delta * 2
            lo = (start - pad) if start else (as_of - pad if n else None)
            raw = self.store.read(base, lo, as_of)
            df = resample(raw, timeframe, self.anchor_for(source, symbol), as_of=as_of)
            if start is not None:
                df = df[df["ts_open"] >= pd.Timestamp(start)]
            if end is not None:
                df = df[df["ts_open"] < pd.Timestamp(end)]
            if not include_incomplete:
                df = df[df["complete"]]
        df = df.reset_index(drop=True)
        return df.tail(n).reset_index(drop=True) if n else df

    def _finer_dataset(self, source: str, symbol: str, timeframe: Timeframe) -> DatasetKey | None:
        for tf in reversed(_ORDER[: _ORDER.index(timeframe)]):
            if timeframe in (Timeframe.D1, Timeframe.W1) or timeframe.seconds % tf.seconds == 0:
                key = DatasetKey(source, symbol, tf)
                if self.store.years(key):
                    return key
        return None

    # ---------------------------------------------------------------- stitching

    def stitch(
        self,
        primary: str,
        secondary: str,
        symbol: str,
        timeframe: Timeframe,
        *,
        secondary_symbol: str | None = None,
    ) -> StitchReport:
        """Store ``stitched-{primary}+{secondary}`` = secondary history before the primary's first bar, then
        the primary. The report (overlap statistics) is kept with the dataset."""
        p = self.store.read(DatasetKey(primary, symbol, timeframe))
        s = self.store.read(DatasetKey(secondary, secondary_symbol or symbol, timeframe))
        combined, report = stitch(p, s, primary, secondary)
        key = DatasetKey(stitched_source_name(primary, secondary), symbol, timeframe)
        self.store.write(key, combined, note=f"stitched {secondary} → {primary}")
        self.store.annotate(key, "stitch", report.model_dump(mode="json"))
        return report

    # ---------------------------------------------------------------- health panel

    def health(self) -> list[q.QualityIssue]:
        out: list[q.QualityIssue] = []
        for key in self.store.datasets():
            info = self.store.info(key)
            out += [q.QualityIssue.model_validate(i) for i in info.get("quality", [])]
            bad = self.store.verify(key)
            if bad:
                out.append(
                    q.QualityIssue(
                        dataset=str(key),
                        kind=q.IssueKind.SOURCE_DISAGREEMENT,
                        severity=q.Severity.ERROR,
                        message=f"stored files changed since download (years {', '.join(bad)}); download again",
                    )
                )
            stitch_info = info.get("stitch")
            if stitch_info and stitch_info.get("warning"):
                out.append(
                    q.QualityIssue(
                        dataset=str(key),
                        kind=q.IssueKind.SOURCE_DISAGREEMENT,
                        severity=q.Severity.WARNING,
                        message=stitch_info["warning"],
                    )
                )
        return out

    # ---------------------------------------------------------------- live

    async def on_quote(self, source: str, quote: Quote) -> None:
        """Feed every live tick here: spread stats, M1 bar building, throttled UI ticks (4 per second)."""
        self.spreads.add_quote(quote)
        builder = self._builders.get(source)
        if builder is None:
            builder = self._builders[source] = BarBuilder(source, self.bus)
        await builder.on_quote(quote)
        if self._throttle.allow(quote, self._now()):
            await self.bus.publish(Tick(source, quote))

    async def close_live_bars(self) -> None:
        """Call every few seconds: closes M1 bars whose minute has ended even if no new tick came."""
        for builder in self._builders.values():
            await builder.flush(self._now())

    def record_live_bars(self) -> Callable[[], None]:
        """Buffer closed live bars for storage (``flush_live`` writes them). Returns an unsubscribe function."""

        def on_bar(e: BarClosed) -> None:
            self._live_buffer.setdefault(DatasetKey(e.source, e.symbol, e.timeframe), []).append(e.bar)

        return self.bus.subscribe(BarClosed, on_bar)

    def flush_live(self) -> int:
        written = 0
        for key, bars in list(self._live_buffer.items()):
            if bars:
                written += self.store.write(key, bars_to_frame(bars), note="live")
            self._live_buffer[key] = []
        return written

    def last_bar_close(self, source: str, symbol: str, timeframe: Timeframe) -> datetime | None:
        cov = self.store.coverage(DatasetKey(source, symbol, timeframe))
        return cov[1] if cov else None


def frame_since(df: pd.DataFrame, since: timedelta, now: datetime) -> pd.DataFrame:
    """Convenience: the bars that closed within the last ``since``."""
    df = normalize(df)
    return df[df["ts_close"] > pd.Timestamp(now - since)].reset_index(drop=True)
