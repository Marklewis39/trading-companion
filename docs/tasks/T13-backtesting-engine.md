# T13 — Backtesting engine with realistic costs

**Phase:** 2 · **Depends on:** T07, T12 · **Effort:** 6–8 days

## Goal
An event-driven backtester that runs **the exact same strategy, risk-manager and execution code** used live,
over historical data, with honest costs — plus a vectorised fast path for parameter sweeps.

## Specifications
- **Event loop**: for each closed bar (all symbols, merged by time) → analysis → strategies → risk manager → simulated
  execution via the **paper broker** fill model (T02). Same code path as live = no "backtest-only" logic.
- **Costs (all on by default)**:
  - Spread: historical spread if available, else per-symbol median from T07 + session multiplier (Asia wider).
  - Slippage: base points + k × ATR; ×3 inside news windows.
  - Commission per lot/side (from account type, e.g. HFM Zero ≈ $3/lot/side — user-editable).
  - Swaps/rollover (triple Wednesday), crypto funding every 8h from history.
  - Stop gaps filled at the open price beyond the stop.
- **Intrabar ambiguity**: if a bar touches both SL and TP, assume **SL first** (pessimistic) unless lower-timeframe data resolves it.
- **Outputs**: trade list, equity curve (balance and **equity incl. open P&L**), exposure, and metrics:
  CAGR, total return, Sharpe, Sortino, Calmar, max drawdown (depth & duration), Ulcer index, profit factor, win rate,
  avg win/avg loss, expectancy (R), trades/month, % time in market, worst month, longest losing streak, cost share of gross P&L.
- **Benchmarks** auto-run alongside: buy-and-hold, and **random-entry with identical exits & sizing** (100 seeds).
- **Fast path**: numba-vectorised signals for sweeps (used by T14), cross-checked against the event engine.

## Steps
1. `lab/backtest/engine.py`, `lab/backtest/costs.py`, `lab/metrics.py`, `lab/report.py` (HTML/JSON report).
2. Deterministic seeds; results hashed with data version + code version + params (reproducibility).
3. Multi-asset portfolio mode with shared risk manager (correlation/heat limits apply).
4. Report: equity & drawdown chart, monthly returns heat-map, trade distribution, cost breakdown — in plain language with
   a summary verdict ("Profitable before costs, **not** after costs").
5. CLI: `app backtest --strategy S1 --symbols XAUUSD,EURUSD --tf D1 --from 2015 --to 2025`.

## Acceptance criteria
- [x] Event engine and fast path agree within 1% on total return for S1/S3 on 3 symbols.
- [x] A strategy that is flat before costs shows negative returns after costs (sanity test).
- [x] Lookahead canary: a strategy that peeks one bar ahead must be caught by the replay test harness.
- [x] Metrics verified against hand-computed fixtures.

## Status (2026-12-15): done

- **Code:** `core/app/lab/`
  - `backtest/engine.py`: the event engine. Every bar: show the next open to the paper broker (`PaperBroker.mark`),
    act on decisions from the closed bar (exits first, then entries through the live `ExecutionEngine`, risk
    manager and pre-send audit), feed the bar (pending orders, stops/targets with stop first, gaps at the open,
    swaps, funding, stop-out), then reconcile into the risk ledger. Signals come from the T12 runner.
    Several markets share one account and one risk manager (portfolio mode). Open trades are closed at the last
    price, so the trade list adds up to the equity change.
  - `costs.py`: spread (historical bar spread, else a typical-spread table you can override, wider in Asian
    hours and around the rollover on intraday bars), slippage (1 point + 2% of ATR per fill, x3 within 15 min of
    a high-impact release), commission per lot per side (0 by default; about 3 on raw-spread accounts). The paper
    broker now also charges the exchange taker fee for crypto.
  - `metrics.py`: CAGR, total return, Sharpe, Sortino, Calmar, max drawdown (depth and days), Ulcer index, profit
    factor, win rate, average win/loss, expectancy (R), trades per month, time in market, worst month, longest
    losing streak, cost share of gross P&L, monthly returns.
  - `backtest/fast.py`: numba fast path for sweeps (one strategy, one market). It mirrors the live rules that bind
    on one market: sizing, loss-streak step-down, cooldown, no averaging down, minimum reward/risk, stop-distance
    checks, max open positions, swaps in money or points. Not modelled: daily/weekly locks, drawdown halt,
    cross-market heat, news blocks, margin, the cost-to-target check.
  - `backtest/fx.py` (2026-12-20): markets priced in another currency (USDJPY, EURJPY in a dollar account) are converted
    at the rate known at each moment, in both simulators. USDJPY uses its own candles; a cross also loads USDJPY.
  - `backtest/benchmarks.py`: buy-and-hold, and random entries with the strategy's own stop (in ATR), target
    (in R), holding time and sizing, 100 seeds, through the fast path.
  - `backtest/canary.py`: replays the strategy on prefixes cut where it fires; any change means look-ahead.
  - `report.py` and `backtest/suite.py`: JSON and a self-contained HTML page. The page has the verdict first, then
    equity and drawdown charts, benchmarks, a monthly heat-map, R histogram, where the money went, refused trades,
    the look-ahead result and notes (survivorship bias for stocks).
  - Reproducibility: a fingerprint of data + code + settings + strategy parameters. There is no randomness
    except the seeded benchmarks.
  - CLI: `python -m app.lab.backtest --strategy s1 --symbols XAUUSD,EURUSD,US30 --tf D1 --from 2018`
    (MT5 read-only; `--crypto BTC/USDT` uses Binance public files). Reports go to `reports/backtests/`.
- **API and panel:** `POST /v1/backtests` runs a strategy on this account's own history and contract specs with
  the user's risk rules (read-only) and saves the report under the data folder. `GET /v1/backtests` lists saved
  summaries. In the Learn tab each strategy has "Test on history", which shows the verdict and the key numbers.
- **Fix found on the way:** `ExecutionEngine.reconcile` only read 7 days of deals. A trade held longer than a week
  was judged on its recent deals only, so the loss streak could be wrong live too. It now reads from the oldest
  closed position's open (regression test in `tests/execution`).
- **Tests:** `core/tests/lab/test_backtest.py` (17): hand-computed metrics, spreads and slippage, next-open fills,
  stop first when a bar spans stop and target, flat-before-costs loses after costs, live risk rules in backtests,
  portfolio limits, reproducibility, fast path vs event engine, seeded benchmarks, the peeking-strategy canary,
  report and verdict wording, P&L adding up to the equity change. API: `tests/api/test_panel.py`.
- **Agreement:** the event engine and the fast path give the same total return to 4 decimals for S1 and S3 on
  three synthetic markets (the tests) and on 3 real MT5 demo markets at two account sizes (12 of 12 runs).
- **First real results** (MT5 demo, D1, 2018 to Dec 2026, $100,000, XAUUSD + EURUSD + US30, standard-account costs):
  - S1 Turtle: +4.0% in 9 years, max drawdown 11.6%, 118 trades, 27% winners, profit factor 1.15. Costs took
    42% of the gross profit, mostly swaps on long gold trades. It beat 85 of 100 random-entry runs: not enough to
    call it an edge. Buy-and-hold averaged +88% over the three markets.
  - S3 MA pullback: -5.7%, lost money even before costs; beat 43 of 100 random runs.
  - On a $10,000 account most gold and US30 Turtle trades are refused: even 0.01 lots would risk more than 0.5%.
- **Fixed 2026-12-24:** a test whose last candle ended at Friday's close could not close its open trades, because the market was
  shut. Their profit counted in the total return but not in the trade list, profit factor or verdict. S2 on ten years of daily data
  showed a profit factor of 0.79 while the account was up 10%. Reports saved before this date can have the same fault.
- **Fixed 2026-12-24:** one market the strategy never traded, often for lack of history, cancelled the random-entry comparison for all
  the others. It now adds nothing to either side.
- **Not built:** historical funding rates for crypto perpetuals (the broker charges a funding rate when one is
  set; none is loaded from history yet). Lower-timeframe data to resolve "stop or target first" (stop first is
  always assumed).

## Pitfalls
- Survivorship bias for stocks (only today's index members); note it in reports.
- Using close price for entries on the same bar the signal was computed is lookahead — fill at next bar open.

## References
- Knowledge base: Evidence & backtesting (costs, pitfalls); Risk (metrics formulas).
