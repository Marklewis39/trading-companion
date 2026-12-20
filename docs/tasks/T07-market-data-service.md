# T07 — Market data service, sessions & symbol registry

**Phase:** 1 · **Depends on:** T02 · **Effort:** 4–5 days

## Goal
A single place that downloads, stores, cleans, resamples and streams price data for every symbol on every
connected platform — guaranteeing **no lookahead** and correct session/time-zone handling.

## Steps
1. **Symbol registry**: merges `SymbolSpec`s from all connectors; canonical name ↔ per-broker name; asset class;
   which account can trade it. Specs refreshed at startup and daily (spreads/swaps change).
2. **History store**: Parquet partitioned `source/symbol/timeframe/year`; DuckDB for queries.
   Incremental download; gap detection (missing bars outside market closures) with repair attempts.
3. **Data quality checks** (each produces a warning record): high < low, close outside [low, high], zero/negative prices,
   spikes > 10× ATR, duplicated timestamps, stale feed (no tick for > N× expected interval during open session).
4. **Resampling**: build higher timeframes from M1 where possible; bars labelled by **close time**; a higher-timeframe
   bar is only visible to consumers *after* it closes (`complete=True`). Provide `align_mtf(base, higher)` using
   backward `merge_asof` on close times — the only approved way to combine timeframes.
5. **Sessions & calendar**: define sessions by **time zone, not fixed UTC hours** (`zoneinfo`):
   Sydney (Australia/Sydney), Tokyo (Asia/Tokyo), London (Europe/London 08:00–17:00), New York (America/New_York 08:00–17:00).
   FX week ≈ Sun 22:00 UTC → Fri 22:00 UTC (DST-adjusted). Instrument trading hours from the broker spec override defaults.
   Holidays: exchange calendars (`exchange_calendars` pkg) for indices/stocks.
6. **Live bus**: closed-bar events and throttled ticks published on the in-process event bus; UI gets 4 Hz max.
7. **Spread tracking**: record live spread per symbol; keep rolling median and percentile — used by the risk manager's
   spread filter and the backtester's cost model.
8. **Public API**: `get_bars(symbol, tf, n|range, as_of)` — `as_of` guarantees point-in-time data for backtests.

## Data sources and quality (knowledge base: "Use the user's broker for history…"; notes: `historical_data_sources.md`)
9. **Source adapters**, each stored as its own `source` partition and never silently mixed:
   - `mt5` (primary for CFDs): read history in date windows to get past "Max bars in chart"; keep the per-bar `spread`.
   - `dukascopy`: bid/ask ticks → M1 for FX, metals and index CFDs, from ~2003.
   - `histdata`: M1, fixed EST (UTC−5).
   - `binance_vision`: bulk klines, aggTrades, fundingRate, mark/index klines (µs timestamps for spot from 2025).
   - `ccxt`: other exchanges.
   - `alpaca`: IEX/SIP, labelled as such.
   - Optional paid: `norgate`/`sharadar` (stocks with delistings) and `tardis` (crypto ticks/L2).
   - **No yfinance in the shipped app** (personal-use terms).
10. **Server-time detection**: infer each MT5 broker's UTC offset per date (weekly open / server vs UTC clock). Handle GMT+2/+3 and the US/EU DST mismatch weeks. Convert to UTC on ingest. Rebuild D1 on the 17:00 New York boundary.
11. **Stitching**: when extending broker history with Dukascopy/Binance, record the stitch date. Over the overlap, record the median close difference and spread difference. Warn when the difference is > 3× typical spread.
12. **Extra quality checks**: stale prices, spread ≤ 0 or > 20× median, coverage % per year, cross-source disagreement. Spikes are flagged, never auto-deleted.
13. **Provenance**: source, download time and SHA-256 per dataset partition. T14 trials reference these hashes.
14. **Licensing**: each install downloads with the user's own access. The app never bundles or redistributes vendor data.
15. **Stocks**: raw prices plus split/dividend factors, point-in-time index membership. **Futures**: continuous back-adjusted series plus unadjusted series, with a volume/OI roll rule.

## Acceptance criteria
- [ ] Broker-offset detector gives the correct UTC offset on fixtures for a GMT+2/+3 NY-close broker, an EU-DST broker and a fixed-GMT broker, including the March and Oct/Nov mismatch weeks.
- [ ] Stitched EURUSD history (broker + Dukascopy) reports overlap statistics, and the backtester can run on either source.
- [ ] Downloading 5 years of H1 XAUUSD + EURUSD + BTCUSDT completes and is resumable.
- [ ] Lookahead test: for every timestamp t, features computed from `get_bars(as_of=t)` equal features computed in live replay.
- [ ] DST transition tests for London/NY sessions in March and October/November.
- [ ] Data-quality warnings appear in the UI's data health panel.

## Pitfalls
- MT5 tick volume ≠ real volume; label it as tick volume everywhere.
- Different brokers' gold prices differ slightly; never mix sources in one series.
- Weekend crypto data is real; weekend FX "bars" are not — don't forward-fill closed markets.

## References
- Knowledge base: Patterns/regimes/timeframes (lookahead rules), Asset profiles (sessions, DST).

## Status (v1 build)
Code lives in `core/app/data/`: `store.py` (Parquet + manifest with SHA-256), `quality.py`, `resample.py`
(`resample`, `align_mtf`, `IncrementalResampler`), `sessions.py`, `server_offsets.py`, `stitch.py`,
`sources.py` (connectors, Dukascopy, Binance public data, HistData CSV import), `live.py` (event bus, tick
→ M1 bars, 4 Hz throttle, spread tracker), `registry.py`, `service.py` (`MarketDataService.sync/get_bars`).

- [x] Broker-offset detector: NY-close, EU-DST and fixed-GMT fixtures incl. the March and Oct/Nov mismatch weeks.
- [ ] Stitched EURUSD (broker + Dukascopy) on real data: code and offline test done; MT5 side downloads fine
      live; Dukascopy answered HTTP 503/429 or timed out on 2026-12-11. Rerun:
      `pytest --run-network --run-mt5 tests/data/test_data_live.py`.
- [x] 5 years of H1 BTCUSDT: complete and resumable (live test). XAUUSD/EURUSD via Dukascopy: see below.
- [x] Lookahead test: live replay of finer bars equals `resample(as_of=t)` at every checked t.
- [x] DST tests for London/New York sessions and New York-close daily bars in March and Oct/Nov.
- [ ] Data-health panel in the UI (the data side, `MarketDataService.health()`, is ready; the panel comes with T29).

Deferred: Alpaca, Norgate/Sharadar, Tardis adapters; stock split/dividend factors and futures rolls (with the
stocks/futures work); live spread persistence.
