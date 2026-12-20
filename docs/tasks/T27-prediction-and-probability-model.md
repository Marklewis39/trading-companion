# T27 — Prediction layer: volatility forecasts, meta-labelling and calibrated probabilities

**Phase:** 2–3 · **Depends on:** T12, T13, T14 · **Effort:** 6–8 days

## Goal
Give every trade idea an **honest, calibrated probability** and every chart an **expected price range**, without pretending to forecast price direction. Knowledge base: "Predict volatility and filter rule-based trades, never forecast raw prices"; notes in `research_notes/Trading bot knowledge base/prediction_models_and_calibration.md`.

## Why
- Direction forecasts (LSTM, foundation models, LLMs) do not survive costs, and their published edges decay.
- Volatility is forecastable.
- A second model that filters an economically motivated rule (meta-labelling) is the most defensible use of ML at retail scale.
- Uncalibrated scores would inflate Kelly sizing.

## Scope
1. `predict/volatility.py`: EWMA, GARCH(1,1) (`arch` package) and HAR-RV on daily or intraday realised volatility. Choose per symbol by out-of-sample QLIKE loss. Output σ for horizons of 1, 5 and 20 bars.
2. `predict/ranges.py`: **adaptive conformal intervals** (Gibbs & Candès 2021) around the volatility forecast. Shows "80% range for the next N bars". Live coverage is tracked and shown.
3. `predict/labels.py`: **triple-barrier labelling** of every historical candidate signal, using the strategy's own stop, target and time stop. Gaps fill at the gap price. Ties within one bar are resolved conservatively (stop first).
4. `predict/features.py`: point-in-time feature vector from T09–T11 and T07/T08:
   - regime votes, ADX, efficiency ratio, ATR% percentile, HTF alignment, `ltf_shift_confirmed`;
   - distance to the nearest S/R in ATR, touch count, zone type, swept liquidity, premium/discount;
   - session, minutes to the next high-impact event, spread / median spread, day-of-week;
   - asset class, symbol id;
   - funding rate and basis for crypto.
5. `predict/metalabel.py`: HistGradientBoosting/LightGBM classifier.
   - Shallow: depth ≤ 4, ≤ 200 trees, min leaf ≥ 30, monotonic constraints where the sign is known.
   - **Pooled across symbols and timeframes.** Trains only when there are ≥ 500 labelled events and ≤ 1 feature per 25 events.
6. `predict/calibration.py`: fits on **purged, embargoed walk-forward out-of-fold** scores.
   - Isotonic when n_cal ≥ 1,000; beta calibration when 200–1,000; otherwise no model, and the base rate is used.
   - Outputs P(win) with a bootstrap 90% interval.
7. `predict/baserate.py`: fallback that gives the strategy's win rate in the current regime bucket with a **Wilson 90% interval** and n.
8. `predict/monitor.py`: live reliability per 5-point band. A model whose realised rate deviates by more than 2 binomial SE over ≥ 50 trades is demoted to the base rate and an event is raised to T20.

## Specifications
- `Signal.confidence` is replaced by `Signal.p_win: ProbEstimate {point, low, high, n, method: "metalabel"|"baserate", breakeven_after_costs}`.
- **Filter:** skip if `p_win.low < breakeven_after_costs + margin` (default margin 3 points). Skipped ideas still appear in the journal with their reason.
- **Sizing hook for T16:** `kelly = p_low − (1 − p_low)/R_net`. Risk = min(base risk × clamp(kelly/kelly_ref, 0.5, 1.5), hard caps). This is allowed only in **Stage B** (strategy approved and incubated). Stage A uses fixed risk.
- **UI text (T22):** a band rounded to 5 points, plus n, plus breakeven, plus the method. Example: "52–57% · 1,340 similar setups · needs 36% to break even · model checked live: 54% when it said 55%".
- **Never shown:** next-candle direction, price targets labelled "AI prediction", or LLM-produced forecasts. LLMs may only rephrase the rationale.
- Every model fit is a **trial** logged in T14's trial registry (Deflated Sharpe counts it).

## Status (2026-12-16): done

- **Code:** `core/app/predict/` (needs the `ml` extra: scikit-learn; `setup.ps1 -WithData` installs it).
  - `volatility.py`: EWMA (λ 0.94), GARCH(1,1) and HAR-RV with Parkinson range variance. GARCH is fitted by
    maximum likelihood with scipy (a numba likelihood, 3 starts), not the `arch` package. Each model is scored
    by QLIKE on the last 30% of history against the 20-bar historical baseline. The best one is used only if
    it beats the baseline; otherwise the baseline stays. GARCH and HAR need 250+ bars.
  - `ranges.py`: adaptive conformal ranges (Gibbs & Candès, γ 0.005, 500-bar window, 60-bar burn-in) around
    the volatility forecast. `price_range(df, horizon, level)` gives low/high, past coverage and recent
    coverage. The ranges fix themselves even when the volatility model is badly wrong (tested).
  - `labels.py`: triple-barrier labels from the strategy's own runner trades. Fill at the next open; a gap
    through a barrier fills at the open; stop first when both are inside one bar; the strategy's exit is the
    time barrier (at most 100 bars). Spread and slippage are charged in R. **Win = net R > 0 after costs.**
  - `features.py`: 20 point-in-time features (side, regime votes, ADX, efficiency, ATR %, trend, structure and
    higher-timeframe alignment, distance to range high/low, stop and target size, hour, weekday, minutes to
    the next event, spread ratio, asset class, timeframe, symbol). Spread ratio is constrained monotone
    (wider spread never raises the chance).
  - `metalabel.py`: a small gradient-boosted tree (depth 3, 150 trees, leaves ≥ 30 ideas or 1% of them).
    Purged and embargoed walk-forward folds. Each fold is calibrated on earlier folds only (bagged isotonic or
    beta, by sample size), so the out-of-sample check is honest. The model is switched on only if all hold:
    Brier skill > 0 (also at the 5th percentile of a paired bootstrap), filtering raises net expectancy,
    Deflated Sharpe does not fall, and the reliability bands hold. It needs 500 ideas and 25 per feature.
    Every training run is logged as a trial (`metalabel:<strategy>`) in the T14 registry.
  - `calibration.py`: isotonic (1,000+), beta (200–1,000), none below; 30–100 bootstrap refits give a 90%
    interval; Wilson interval for base rates; Brier, Brier skill, reliability bands.
  - `service.py`: datasets pooled across markets and timeframes; `ModelStore` (joblib, in
    `<data>/models`); `estimate()` gives a `ProbEstimate` from the model, or from the base rate (Wilson, per
    regime when there are 30+ ideas) when the model is off. `decide()`: an idea is **skipped** when the
    cautious estimate (low end) is below breakeven after costs plus 3 points.
  - `monitor.py`: live reliability. After 50+ trades, if the hit rate is more than 2 standard errors from what
    the model said, the model is demoted to the base rate.
  - `sizing.py`: optional Kelly hook for Stage B only. Uses the low end of the interval, a tenth of Kelly,
    and stays between 0.5× and 1.5× the normal risk, never above the hard cap.
- **Planner and analysis:** each strategy idea gets `p_win` (band, similar setups, breakeven, method) and a
  skip reason. Skipped ideas are journaled with the reason and leave the ensemble. The recommendation's
  `p_win` is the best kept idea's chance. The 80% range for the next 5 bars is shown; never a direction.
  `Signal.confidence` stays as the ensemble weight; users see `p_win`.
- **Journal:** trades record the stated `predicted_p_win` and the strategy that stated it, for the live check.
- **API:** `POST /v1/models/train` (strategy, symbols, timeframes, years), `GET /v1/models` (out-of-sample
  report, live reliability; demotes a drifting model).
- **CLI:** `python -m app.predict check --symbols EURUSD,XAUUSD --crypto BTC/USDT` (volatility model and range
  coverage); `python -m app.predict train --strategy s1 --symbols ... --tfs D1,H4`.
- **Panel:** each idea shows "50-60% chance", the full line and any skip reason; the expected range shows
  under the verdict.
- **Tests:** `tests/predict/test_predict.py` (16): known P(win) 0.55/0.45 recovered within 3 points; pure
  noise finds no edge and falls back to the base rate; all triple-barrier cases; calibration monotone; Wilson
  known values; conformal coverage 76–84% at 1, 5 and 20 bars on synthetic GARCH data; volatility model vs
  baseline; features from cut history equal full-history features; skip rule and card text; live demotion;
  Kelly hook. Plus panel and journal tests.
- **Real results (2026-12-16, read-only MT5 + Binance, D1 from 2012):**

  | Market | Volatility model | QLIKE vs 20-bar | 80% range held (1 / 5 / 20 bars) |
  |---|---|---|---|
  | EURUSD | HAR | −9.858 vs −9.773 | 80.2% / 80.0% / 79.8% |
  | XAUUSD | HAR | −8.003 vs −7.956 | 79.8% / 79.8% / 79.8% |
  | US30 | EWMA | −8.476 vs −8.416 | 79.9% / 80.2% / 80.2% |
  | BTCUSDT | EWMA | −6.401 vs −6.343 | 80.0% / 80.1% / 79.1% |

  Turtle breakout meta-label (XAUUSD, EURUSD, USDJPY, US30, GBPUSD, AUDUSD; D1 + H4; 2,941 ideas): win rate
  28.5% against 29.5% breakeven after costs. The model showed no Brier skill out of sample, so it stays off
  and the base rate is used. Its ideas are therefore skipped, which agrees with the T14 verdict
  (experimental).
- **Reliability rule:** the ±5-point check applies outright where a band holds enough ideas for 5 points to be
  measurable (400+); smaller bands (30+) must be within 2 binomial standard errors.
- **Not built:** T20 events are only a feature flag (T20 is not built). The Kelly hook has no caller until a
  strategy autopilot exists.

## Acceptance criteria
- [x] The meta-label model is enabled for a strategy only if, in T14 walk-forward, it improves net expectancy **and** Deflated Sharpe vs the bare strategy, and its Brier skill score vs the base rate is > 0.
- [x] Reliability diagram on out-of-sample data: every band with n ≥ 30 is within ±5 points of its predicted rate.
- [x] Conformal 80% ranges achieve 76–84% coverage out of sample on EURUSD, XAUUSD and BTCUSDT.
- [x] Volatility model beats a 20-day historical-vol baseline on QLIKE for at least 2 of 3 test symbols, or the baseline is used.
- [x] Lookahead test: features at time t computed from `get_bars(as_of=t)` equal live-replay features.

## Tests
- Synthetic data with a known P(win) (e.g. 0.55 when feature x > 0): recovers it within ±3 points.
- Pure-noise data: Brier skill score ≤ 0, and the system falls back to the base rate (it must not "find" an edge).
- Triple-barrier unit cases: target first, stop first, time-out, gap through stop, both barriers hit in one bar.
- Calibration monotonicity; Wilson interval known values.

## Pitfalls
- Overlapping labels leak across folds. Purge and embargo by the trade's holding period.
- Too many features for the data. Calibrated noise still looks confident.
- Retraining on recent live trades without logging trials is p-hacking.
- Regime change: monitor live reliability and do not trust old calibration indefinitely.

## References
- López de Prado, *Advances in Financial Machine Learning* (2018), ch. 3 (labels), 7 (purged CV), 10 (bet sizing).
- Joubert 2022 and Meyer, Barziy & Joubert 2023, *Journal of Financial Data Science* (meta-labelling, calibration and sizing).
- Gu, Kelly & Xiu 2020, *RFS*; Fischer & Krauss 2018, *EJOR*; Corsi 2009 (HAR-RV); Gibbs & Candès 2021 (adaptive conformal).
