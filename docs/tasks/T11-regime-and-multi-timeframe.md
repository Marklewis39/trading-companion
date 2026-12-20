# T11 — Market regime detection & multi-timeframe context

**Phase:** 1 · **Depends on:** T09, T10 · **Effort:** 4–5 days

## Goal
For every symbol and timeframe, answer two questions in real time: **"What kind of market is this right now?"**
(trending up/down, ranging, high-volatility/chaotic) and **"What do the higher timeframes say?"** — then let
strategies activate only in the regimes they suit.

## Why
Wilder estimated markets trend only ~30% of the time; trend tools whipsaw in ranges and mean-reversion tools
get run over in trends. Regime gating is one of the cheapest robustness improvements available.

## Specifications
**Regime votes** (practitioner thresholds — tune in T14 walk-forward, never in-sample):
| Signal | Trending | Ranging |
|--------|----------|---------|
| ADX(14) | > 25 (enter), stay until < 20 | < 20 |
| Kaufman Efficiency Ratio (10) | > 0.35 | < 0.20 |
| Choppiness Index (14) | < 38.2 | > 61.8 |
| Slope of EMA50 normalised by ATR | |slope| > 0.1 ATR/bar | ≈ 0 |
| Hurst exponent (rolling 100–200) | > 0.55 | < 0.45 |

- **Classifier**: majority vote with **hysteresis** (stricter thresholds to enter a state than to leave it) + minimum
  dwell time (e.g. 5 bars) to stop flicker.
- **Direction**: sign of EMA50 slope + structure (HH/HL vs LH/LL from T10).
- **Volatility state**: ATR(14) percentile over 252 bars → low (<20th), normal, high (>80th), extreme (>95th).
- **Optional HMM** (stretch): 2–3 state Gaussian HMM on returns (`hmmlearn`) using **filtered** (forward-only) probabilities —
  never Viterbi/smoothed paths (they use the future). Used as a high-volatility risk filter.

**Multi-timeframe (MTF) stacks** (factor ≈ 4–6, Elder triple screen):
| Style | Bias | Setup | Entry |
|-------|------|-------|-------|
| Position | W1 | D1 | H4 |
| Swing (default) | D1 | H4 | H1 |
| Day | H4 | H1 | M15 |
| Scalp (advanced only) | H1 | M15 | M5/M1 |

- `MTFContext` = {bias direction + regime of each layer, key levels from higher TF, distance to them in ATR}.
- Higher-TF values must be read through `align_mtf` (T07): **last closed higher-TF bar only**.

## Steps
1. `analysis/regime/` classifier + `analysis/mtf/` context builder; streaming updates on bar close.
2. Strategy metadata declares `suitable_regimes`; Strategy Engine (T12) skips signals outside them.
3. UI summary sentence: "Gold is in a **strong uptrend** on the daily chart, **pulling back** on the 4-hour, volatility **high**."
4. Evaluation notebook: regime labels vs forward realised trend/volatility, out-of-sample.

## Additions from the YouTube course review
- **Bias mode** setting for the HTF layer: `structure` (default) | `ema200` (price above/below EMA200, V4) | `both` (must agree).
- **"Volatile trend" sub-state**: closes holding above/below MA20 → enables breakout/flag strategies (V3).
- **Choppy/indecisive = no trade** (all videos) is already the `range`/`chaotic` gate; make the UI say it in those words.
- **Preset stacks** from the courses: Day trader H4→H1→M30→M15 (V4), SMC H4→M15→M1 (V5), Beginner D1 only (V2).
- **LTF alignment check** (V5): entry allowed only after the lower-timeframe internal structure shifts in the HTF direction (`ltf_shift_confirmed: bool` in `MTFContext`).

## Acceptance criteria
- [x] Hysteresis prevents more than N regime flips per 100 bars on random-walk data (N = 6; about 5 with hysteresis and an 8-bar dwell, about 16 from the raw votes).
- [x] Lookahead test: MTF context at time t identical in batch and replay.
- [x] HMM uses forward probabilities only (unit test against a smoothed result showing difference).
- [x] Plain-language summary generated for every watched symbol.

## Pitfalls
- Regime thresholds tuned on the same data used to evaluate strategies = overfitting.
- A D1 bar for FX "closes" at 22:00 UTC (NY 17:00), not midnight; use broker/session-aware daily boundaries.

## References
- Knowledge base: Regimes & multi-timeframe; Indicators (ADX, ATR).

## Status (2026-12-15): done

- **Code:** `core/app/analysis/regime/` (`classifier.py`: the five votes, hysteresis, dwell, direction, volatility
  state, "volatile trend", `allows()` gate for T12's `suitable_regimes`, `RegimeReader` streaming; `hmm.py`: 2-3 state
  Gaussian HMM in numpy, filtered probabilities only, walk-forward refits) and `core/app/analysis/mtf/` (`STACKS`
  presets incl. the course stacks, `MTFBuilder` / `build`, bias modes `structure` / `ema200` / `both`, nearest
  higher-timeframe support and resistance with distance in ATR, `ltf_shift_confirmed`, plain-language `summary()`,
  `resample_stack` with the 17:00 New York daily close for FX/metals/CFDs and 00:00 UTC for crypto).
- **Choices:**
  - Votes need 3 of 5. Each threshold has an enter and a looser stay value; the stay values are not in the spec
    table and were set halfway to the opposite state (ADX 20, ER 0.25/0.30, choppiness 50, slope 0.05/0.06,
    Hurst 0.50).
  - Dwell is 8 bars, not 5: 5 left about 6 flips per 100 random-walk bars, 8 gives about 5.
  - A trend needs EMA50 slope and structure (HH/HL vs LH/LL) to agree on the direction; until they do, it is
    "unclear". The direction is then held until both agree the other way.
  - Hurst uses how the spread of log-price changes grows with the lag, over 128 bars and lags 2-16, without
    demeaning (demeaning pulled a random walk down to about 0.45).
  - The HMM was written in numpy (about 100 lines) instead of adding `hmmlearn`. It is not used in plans yet:
    it is a risk-filter input for T12/T15.
  - "Tradeable" (the no-trade gate) needs a trend on the bias chart and, with more than one layer, a trend on the
    entry chart. Range, choppy and chaotic all say "no trade" in the summary.
- **In the app:** every plan shows a multi-timeframe sentence above "What the chart shows", plus the nearest
  higher-timeframe levels with their distance in ATR. The stack follows the plan's timeframe (H1 -> swing,
  M15 -> day, M5 -> scalp). Every watched market shows the swing-stack sentence (cached 5 minutes), and the trend
  chip now comes from the daily regime instead of EMA50/200 alone. Checked live on the MT5 demo. The first Watch load
  took about 45 s because MT5 downloads 4-hour and 1-hour history on first use; later loads are quick.
- **Tests:** `core/tests/analysis/test_regime.py`, 23 tests. They cover each signal on hand-built series,
  trend/range labelling, flips on random walks vs the raw votes, the dwell, and prefix runs equal to the full run.
  They also cover the HMM (finds the calm and wild states; smoothed differs from filtered; walk-forward prefix
  equality), MTF batch vs replay, last-closed-bar reading, daily-close anchors, bias modes and presets, and the
  no-trade wording. Moving the higher-timeframe read 4 hours ahead made the replay tests fail, as they should.
- **Evaluation** (`python -m app.analysis.regime_study`, report in `docs/studies/regime-stats.md`, H1, 3 years,
  XAUUSD / EURUSD / US30 from the MT5 demo, BTCUSDT from Binance public data):
  - The volatility state predicts volatility well: the next 20 bars' range rises from "low" to "extreme" on
    every market (e.g. XAUUSD 1.32 to 2.48 times the median bar).
  - The trend and range labels do **not** predict the next 20 bars. Forward efficiency is about the same for trend
    and range labels, and moves in the labelled trend's direction are within noise (hit rates 44-54%).
  - So the labels describe the market as it is now. They are useful for choosing which strategy family applies,
    but they are not an edge on their own. T14 walk-forward decides whether gating helps.
- **Not done here:** strategies declaring `suitable_regimes` arrive with T12, which will call `allows()`. Plans do
  not change their verdict on regime yet; the sentence tells the user.
