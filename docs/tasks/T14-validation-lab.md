# T14 — Validation lab & strategy approval gate

**Phase:** 2 · **Depends on:** T13 · **Effort:** 5–7 days

## Goal
Decide, with statistics, whether a strategy has a real edge on a given market *after costs* — and only then
allow it to trade beyond paper. This is the app's main defence against overfitting and folklore.

## Approval checklist (all must pass; numbers are defaults)
1. **Data hygiene**: point-in-time data, no lookahead (replay test), survivorship noted.
2. **Holdout**: final 20–30% of history untouched until the end; evaluated **once**.
3. **Walk-forward**: rolling optimise-on-N-years / test-on-next-year windows; report out-of-sample (OOS) metrics only.
4. **Minimum sample**: ≥ 100 OOS trades (≥ 30 for slow D1/W1 trend systems with a flag), ≥ 3 years and ≥ 2 regimes.
5. **After-cost edge**: OOS expectancy > 0 and profit factor > 1.15 after spread, commission, swaps, slippage.
6. **Cost stress**: still profitable at **2× costs** (moderate) — strategies that die at 2× are flagged "cost-fragile".
7. **Beats random**: OOS Sharpe above the 95th percentile of the random-entry baseline (T13).
8. **Deflated Sharpe Ratio** (Bailey & López de Prado) ≥ 0.95 given the number of trials logged.
9. **Probability of Backtest Overfitting** (CSCV) < 0.2 when parameters were optimised.
10. **Parameter robustness**: performance surface is a plateau — ±20% on each parameter keeps OOS Sharpe ≥ 50% of best.
11. **Cross-market sanity**: works (or at least doesn't collapse) on related markets (e.g. EURUSD → GBPUSD).
12. **Paper trading**: ≥ 30 days or ≥ 20 trades live-paper with results inside the backtest's 5–95% Monte Carlo band.
13. **Event sensitivity** (reported, not pass/fail): expectancy inside vs outside ±2 h of Tier-1 events and on shock days (T08). A significantly worse in-event result sets `event_sensitive=True`, so T08 pauses the strategy around events.
14. **News strategies N5** are evaluated only on post-install forward data (LLM look-ahead ban).

## Steps
1. **Trial registry**: every backtest run is logged (strategy, params, data range) → trial count feeds DSR/PBO. No silent re-runs.
2. Implement walk-forward, purged/embargoed CV (for ML strategies), CSCV-PBO, DSR, Minimum Track Record Length.
3. **Edge-decay haircut**: displayed expected performance = OOS × 0.5 for published/textbook strategies (McLean & Pontiff:
   ~58% decay after publication).
4. **Approval record** per (strategy, version, symbol, timeframe, broker cost profile): status `experimental | paper | approved | retired`,
   metrics, date, expiry (re-validate every 6 months or after 2× expected drawdown).
5. **Live monitoring**: if live drawdown exceeds the 95th percentile of simulated drawdowns, or live expectancy is below
   the simulated 5th percentile after ≥ 30 trades → auto-downgrade to paper and notify.
6. UI: "Strategy report card" with green/amber/red per checklist item in plain language.

## Acceptance criteria
- [x] A known-overfit strategy (e.g. optimised random indicator soup) is rejected by DSR/PBO (test).
- [x] S1 (Donchian) on a diversified basket passes or fails with a fully explained report.
- [x] Trial registry cannot be bypassed by the CLI.
- [x] Auto-downgrade fires in a simulated live drawdown test.

## Status (2026-12-16): done

- **Code:** `core/app/lab/`
  - `validation.py`: the lab. It tries a grid of settings (every choice, true/false, and low / middle / high /
    default for numbers; at most 48, seeded sample, current settings first) on the fast path. Several markets
    are combined with equal weight. The last 25% of history is kept back. Walk-forward on the rest: choose on
    3 years, test on the next 1 (shorter histories: half and a sixth). Then the 14-item checklist as written
    above, a status, an approval record, and a JSON + HTML report card.
  - `stats.py`: Sharpe, skew/kurtosis, PSR, Deflated Sharpe Ratio (expected best Sharpe after N trials),
    Minimum Track Record Length, CSCV-PBO (16 blocks, all 12,870 splits, vectorised), bootstrap bands, Welch t.
  - `registry.py`: `lab.db` (SQLite, in the data folder) with three tables:
    - trials: one row per distinct test, re-runs counted in `runs`; DSR uses the count and the spread of their
      Sharpe ratios;
    - holdouts: the start date is locked at the first look; a later look with other settings or code shows
      red "already used";
    - approvals: per strategy, version, markets, timeframe and cost profile; status
      `experimental | paper | approved | retired`, metrics, expiry 6 months.
  - `monitor.py`: live monitoring. Live trades of an approved strategy (journal, `venue=live`, since approval)
    are checked against bootstrap bands from its out-of-sample trades. A drawdown beyond the 95th percentile or
    twice the walk-forward drawdown, an average below the 5th percentile after 30 trades, or an expired
    approval sends it back to paper. It also sends an urgent `strategy paused` notification when a notifier is
    attached; the app has none yet, so the panel shows the status instead.
  - The suite (`backtest()`), the CLI and the panel's backtests always log trials. There is no option to turn
    this off; the CLI has no such flag (tested).
  - Edge-decay haircut: expected live Sharpe, CAGR and expectancy are half the out-of-sample figures for
    library (published) strategies.
  - Cost stress: `CostSettings.multiple` scales spread, slippage, commission, exchange fees and swap charges
    (credits are not scaled) in both the fast path and the event engine.
- **Gate:** `StatusStore` now records the markets an approval covers. The execution engine asks
  `live_allowed(strategy, symbol)`, so an approval on XAUUSD does not let the strategy trade EURUSD live. Old
  status files still load. `approved` needs every blocking check green, paper trading included. Passing the
  history checks without paper results gives `paper`.
- **Journal:** closed trades now carry `tags.venue` (`paper` or `live`), so paper evidence and live monitoring
  read the right trades.
- **Faster features:** `features_for` caches per price frame and timeframe; the lab asked for the same
  features dozens of times. A synthetic validation went from 40 s to 21 s.
- **API and panel:**
  - `POST /v1/validations` runs the lab on this account's history (read-only; 15 years on D1 by default, plus
    related markets and this strategy's paper trades) and returns the report card. `GET /v1/validations`
    lists approval records.
  - The core re-checks approvals every 5 minutes.
  - Learn tab: "Check for approval" beside "Test on history" shows the card with a green / amber / red dot per
    item.
  - CLI: `python -m app.lab.backtest --strategy s1 --symbols XAUUSD,EURUSD,USDJPY,US30 --from 2008 --validate`.
- **Tests:** `core/tests/lab/test_validation.py` (14):
  - PSR/DSR against published values; PBO high on noise and low with a real edge; bands; cost multiple;
  - grid and neighbours;
  - indicator soup over 40 seeds rejected by DSR/PBO;
  - Turtle basket report card fully explained;
  - holdout locked after one look; paper item;
  - trials counted once; CLI cannot skip the registry;
  - per-market gate; auto-downgrade on a simulated live drawdown; average and expiry checks.
  - API: `tests/api/test_panel.py::test_validation_from_the_panel`. Tests now run with `TC_HOME` set to a temp
    folder, so they never touch the real data folder.
- **First real result** (MT5 demo, D1, 2008 to Dec 2026, XAUUSD + EURUSD + USDJPY + US30, standard-account
  costs; USOIL not on this account). S1 Turtle is **not approved**:
  - 12 walk-forward years: +0.4% out of sample, Sharpe 0.04; 225 trades, 0.14 R per trade, profit factor 1.19.
  - Kept-back 2022 to 2026: +2.9%, 117 trades, 0.09 R per trade.
  - Fails four checks: double costs (-1.0%); random entries (their 95th percentile Sharpe 0.33); Deflated
    Sharpe 0.41; PBO 39%.
  - Related markets (GBPUSD, AUDUSD, US500) are slightly negative.
  - This was run in a scratch data folder, so your real holdout for this basket is still unused.
- **Not built:** purged/embargoed CV is for ML strategies (T27 will add it when there are any). Shock-day event
  sensitivity waits for T08's shock-day labels (±2 h of high-impact releases is measured). No strategy sets
  `forward_only` yet; the AI news strategy (N5) will.

## Pitfalls
- Re-using the holdout after seeing its result turns it into training data — lock it.
- Short histories (crypto) → fewer regimes; demand cross-asset support.

## References
- Knowledge base: Evidence & backtesting (DSR, PBO, walk-forward, edge decay).
