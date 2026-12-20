# T10 — Market structure, support/resistance, SMC features & patterns

**Phase:** 1 · **Depends on:** T09 · **Effort:** 6–8 days

## Goal
Turn the visual things traders look for on charts into precise, testable, non-repainting algorithms:
swing points, trend structure, support/resistance, Smart Money Concepts (BOS, CHoCH, FVG, order blocks,
liquidity), candlestick patterns and chart patterns.

## Why
These concepts power the explanations users understand ("price broke structure above the last swing high")
and are features the strategy engine can test. The knowledge base shows most have **weak or unproven edge on
their own** — so they are built as *features with evidence grades*, not as trade rules by default.

## Specifications
1. **Swing points (fractals)**: swing high at bar i if `H_i` is the max of `[i−k, i+k]`; **confirmed at bar i+k**
   (timestamp the confirmation, not the extreme). Defaults k=2 (fractal), k=5 (internal), k=50 (major, LuxAlgo-style).
   ZigZag alternative with ATR-based threshold (e.g. 2×ATR) — last leg flagged `provisional`.
2. **Trend structure**: sequence of confirmed swings → HH/HL (up), LH/LL (down), else range.
3. **BOS / CHoCH**: BOS = close beyond the last confirmed swing in the trend direction; CHoCH = first close beyond
   the last swing *against* the trend. Config: confirm on **close** (default) or wick.
4. **Fair Value Gap**: bullish if `L[i] > H[i−2]` (gap between candle 1 high and candle 3 low); bearish mirror.
   Optional min-size filter (≥ 0.25×ATR). Track "mitigated" when price trades back into the gap.
5. **Order block**: last opposite-colour candle before a displacement move that produces a BOS; zone = that candle's
   range (or body). Track mitigation/invalidation (close through the zone).
6. **Liquidity pools**: equal highs/lows within `0.1×ATR(200)` (≥2 touches); **sweep** = wick beyond the pool and close back inside.
7. **Premium/discount**: position of price within the current swing range (above 50% = premium).
8. **Support/resistance zones**: cluster confirmed swing points (DBSCAN or simple bucketing with width 0.25–0.5×ATR);
   strength = touches × recency weight; add prior day/week high-low, round numbers (e.g. XAUUSD every $10/$50), pivots.
9. **Candlestick patterns** (ATR-relative definitions): engulfing, pin bar/hammer/shooting star (wick ≥ 2× body, body in
   top/bottom third), doji (body ≤ 10% of range), inside bar, morning/evening star, three soldiers/crows, marubozu, harami.
   Each emits `{pattern, direction, location_context}` (at S/R? after trend?).
10. **Chart patterns** (on confirmed swings): double top/bottom (peaks within 0.5×ATR, separated ≥ 10 bars), head &
    shoulders and inverse, triangles/wedges (regression lines on swing highs/lows with slope rules), flags (sharp pole
    ≥ 3×ATR then tight counter-channel), rectangles. Measured move targets but **first target 0.6–0.8 of the measured move**
    (Bulkowski: full target hit only 60–70% of the time).
11. **Wyckoff helpers**: spring (break below range low then close back inside on above-average volume) and upthrust (mirror).
12. **Evidence grade** attached to each feature from the knowledge base (e.g. engulfing = "weak", FVG = "experimental").

## Steps
1. Implement in `analysis/structure/` and `analysis/patterns/`; every detector is streaming + batch.
2. **Non-repainting guarantee**: a detector's output at time t never changes after t (test by replay).
3. Chart overlay data format (boxes, lines, labels) for UI and extension.
4. Plain-language description for each detection ("Buyers stepped in at $2,340 three times — support zone").
5. Baseline study notebook: for each pattern, forward returns at 1/5/20 bars vs random bars of same regime, on each asset
   class. Store results as the feature's measured stats (shown in UI).

## Additions from the YouTube course review (knowledge base § "Popular YouTube courses…")
13. **Objective trend state (V3)**: `trend_mode="pullback_extreme"` — uptrend holds until a **close below the lowest low of the latest pullback**; new impulse = close above prior high. Offer alongside the HH/HL swing method; T14 decides which works per market.
14. **Run/pullback phase** label for the current leg (impulse vs retracement) on every timeframe.
15. **Order-block 4-rule validator (V5)**, each rule toggleable: (a) pivot candle closes beyond previous candle's low/high, (b) move leaves an FVG, (c) unmitigated, (d) caused a BOS/market shift.
16. **Zone outputs** carry: `range_zone` and `pivot_zone` (single-candle refinement), `near|extreme` classification (extreme = origin at the strong high/low), `fresh|mitigated`, `swept_liquidity: bool`, `in_premium|in_discount`.
17. **Flip zone**: demand that broke the last strong high after a supply zone failed (mirror for supply); confirmed by a higher low / lower high.
18. **Inducement**: minor swing inside a pullback just before a POI (experimental).
19. **FVG midpoint (50%)** level exposed as an entry reference (V1, V5).
20. **"38.2% candle"** (V3): body entirely above (bullish) / below (bearish) the 38.2% level of the candle's own range — preferred objective pin-bar definition.
21. **Engulfing FX variant** (V3): colour change and body larger than previous body, wicks ignored.
22. **Close-beyond trigger** (V2/V3): close below previous low (sell) / above previous high (buy).
23. **Double top/bottom termination-zone rule** (V3): zone = first top's highest body → highest wick; second top must touch, no close beyond; confirmation = close through neckline; entry reference = neckline retest.
24. **Flags/wedges** with breakout-retest reference levels; **angular S/R** (trendline through pullback closes); **round-number levels** (FX x.x000/x.x500; gold $10/$50) as zone-strength inputs; **S/R touch count**.
25. **RSI divergence** detector (price HH + RSI LH, and mirror), used only with S/R context.

## Acceptance criteria
- [x] Every addition above (13–25) has unit tests with hand-built bar fixtures and a replay non-repaint test (flip zone: checked against its definition on random data instead of a hand-built chart).
- [x] Replay test proves no detector repaints.
- [x] FVG/BOS/CHoCH outputs match the open-source `smartmoneyconcepts` Python library on fixtures (same settings) or differences are documented.
- [x] Pattern stats notebook produced for XAUUSD, EURUSD, BTCUSDT, US30 (a generated report: `docs/studies/pattern-stats.md`).
- [x] Every detection has a human-readable explanation.

## Pitfalls
- Swing points are only knowable k bars later — using the extreme's timestamp is lookahead.
- Pattern definitions are fuzzy; publish exact parameters in the UI so users see what the bot means.
- FVGs appear in random data too; "gaps get filled" is near the base rate.

## References
- Knowledge base: Patterns & reliability; Strategy families (ICT/SMC, Wyckoff, Brooks).

## Status (2026-12-15): done

Code: `core/app/analysis/structure/` (swings, trend, smc, levels), `core/app/analysis/patterns/` (candles, chart),
`core/app/analysis/features.py` (Detection, Zone, evidence grades and exact rules), `core/app/analysis/chart_reading.py`
(`analyze()` batch, `ChartReader` streaming, summary text, overlay/drawing formats), `core/app/analysis/study.py`
(baseline study). Tests: `core/tests/analysis/test_structure.py`.

- **Non-repainting:** every detection has `at` (the bar whose close made it known); later events are stored as bars
  (`touched_at`, `broken_at`), so `as_of(t)` rebuilds what was known at bar t. The replay test re-runs all detectors
  on every prefix and compares; an injected lookahead (swing time = extreme's bar) makes it fail.
- **Streaming:** `ChartReader.update(bar)` re-runs the detectors over a rolling window (default 1500 bars) and returns
  what became known at that bar; identical to batch when the window covers the history (tested). About 0.6 s per
  1500 bars, so it suits H1 and slower; a faster incremental version can come later if M1 needs it.
- **`smartmoneyconcepts` comparison** (v0.0.27, 3000 random H1 bars, 2026-12-15): FVGs identical (1527/1527, same
  top, bottom and mitigation bar). Ours is reported one bar later, at the close of the third candle; the library
  indexes the middle candle, which needs the next bar (lookahead if used live). Our FVG list also includes gaps whose
  middle candle has the other colour; the library skips those. BOS/CHoCH: 124 of the library's 140 breaks have the
  same level, direction and breaking bar in ours. Differences: the library's swing window is 10 bars ending 5 after
  the pivot (asymmetric), it removes swings using later swings (repaints), and it labels BOS vs CHoCH from a 4-swing
  price pattern; ours labels from the sequence of breaks (CHoCH = first break against the last one). A CI test keeps
  our FVG equal to the library's formula.
- **Choices worth knowing:** inducement = the first minor (k=2) swing of the pullback after a break, before the
  zone is reached (only the first, so it cannot repaint). Order-block rule (c) "unmitigated" is read at any bar with
  `fresh(t)`. Round numbers: FX every 50 pips (JPY 0.50), gold $10/$50, others by price size.
- **In the app:** plans carry `chart` (plain-language lines: trend and the level it holds above, nearest support and
  resistance, recent events), shown as "What the chart shows" on the plan card; the MT5 overlay draws the nearest
  support/resistance and fresh zones as boxes.
- **Pattern study** (`python -m app.analysis.study`, report in `docs/studies/pattern-stats.md`): MetaQuotes demo
  (XAUUSD, EURUSD, US30) and Binance public data (BTCUSDT), H1, 3 years (Dec 2023 to Dec 2026). Forward moves after each pattern vs all bars with the same trend state and hour
  of day, events thinned to at least h bars apart. XAUUSD and BTCUSDT: no pattern beyond |z| 3 at 20 bars. EURUSD: one (bearish
  flag, z -3.1, consistent with chance across ~150 rows). US30: 22 rows beyond |z| 3, but bullish and bearish
  versions of the same pattern both point to price rising afterwards (dips were bought in this period), so it is a
  market-wide drift around active bars, not a pattern effect. Conclusion matches the knowledge base: no pattern is a
  standalone edge here; T13/T14 test them as filters. A planted-effect test checks the study finds a real edge with
  the right sign.
- **Not done here:** the planner's stop/target logic still uses fractal swings (T12/T14 decide whether zones improve
  it); pattern stats are measured by the study script, not yet shown per pattern in the UI.
