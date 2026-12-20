# T18 — Copy-trading analytics & danger detection

**Phase:** 7 · **Depends on:** T13 · **Effort:** 6–8 days

## Goal
Given a trader's trade history (obtained legitimately), score their skill vs luck, detect dangerous strategies,
and produce a clear "Copy / Watch / Avoid" verdict with reasons.

## Legitimate data sources (respect terms of service)
| Source | How |
|--------|-----|
| MT4/MT5 account of another trader | **Investor (read-only) password** shared with permission → T03/T04 read-only mode |
| eToro | Official public API (copy/rankings endpoints) |
| Own accounts | Any connector's history |
| Statements | Import MT4/MT5 HTML statements, Myfxbook CSV exports, exchange CSVs |
| ❌ MQL5 Signals scraping | Explicitly prohibited by MQL5 rules — do not build |
| ❌ Undocumented exchange leaderboard scraping | Only if the platform's terms allow; off by default |

## Metrics (equity-curve based; deposits/withdrawals removed via time-weighted return)
Sharpe, Sortino, Calmar, max drawdown (on **equity**, not balance), recovery factor, profit factor, win rate,
avg win/avg loss, expectancy, Ulcer index, % profitable months, monthly return skew/kurtosis, track length,
trades count, average holding time, leverage used.

**Skill vs luck:**
- Probabilistic Sharpe Ratio (PSR) vs benchmark 0 → require ≥ 0.95.
- Minimum Track Record Length (MinTRL) — e.g. monthly Sharpe 0.3 needs ~32 months (≈50 with negative skew).
- Selection-bias adjustment when choosing the best of many traders (Deflated Sharpe with N = traders screened).
- Hard gates: ≥ 12 months live (24 preferred), ≥ 100 trades, PSR ≥ 0.95.

## Danger detectors (each returns score 0–1 + evidence trades)
| Pattern | Heuristic |
|---------|-----------|
| **Martingale** | lot size after a loss ÷ after a win > 1.5 median; regression of log(lot) on prior-loss streak length positive & significant |
| **Grid** | ≥ 3 same-direction positions in one symbol open simultaneously with near-constant price spacing (CV < 0.2) |
| **Averaging down** | adds to a position while it's in loss |
| **No stop-loss** | % trades without SL > 50% or max adverse excursion ≫ avg loss |
| **Hidden drawdown** | floating equity drawdown ≫ closed-balance drawdown (smooth balance curve, ugly equity) |
| **Disposition effect** | avg losing hold time > 2× winning hold time; PGR − PLR > 0 |
| **High leverage** | effective leverage > 10:1 or margin level < 200% at any time |
| **Stats manipulation** | large deposits after drawdowns; account restarts |
| **Strategy drift** | change in symbols, holding time or size distribution between halves of the track record |
| **Win-rate trap** | win rate > 85% with avg loss > 3× avg win |

## Output: trader card
Overall score (0–100), verdict **Copy / Watch / Avoid**, top reasons in plain language
("Uses a martingale: lot size doubles after losses — one bad streak can wipe the account"), equity vs balance chart,
monthly returns, detectors panel, recommended copy allocation (via T15 Monte Carlo on their trade history).

## Acceptance criteria
- [x] Synthetic martingale, grid and no-SL histories are flagged with score > 0.8.
- [x] A long, steady, stop-using history passes.
- [x] Deposits/withdrawals don't distort returns (TWR tests).
- [x] No connector or importer performs prohibited scraping.

## Status (2026-12-20): done
- **Package** `core/app/copytrade/`:
  - `importers.py`: MT4 HTML statement, MT5 HTML report (UTF-16, hidden cells, part of a history), Myfxbook CSV and other
    CSVs of closed trades. The file type is recognised from its content. Names and account numbers are not kept.
  - The account open in MetaTrader 5 (`Mt5Connector.track_record`). To check another trader, the user logs MetaTrader in
    with the investor password; the app never sees it.
  - `equity.py`: equity rebuilt from the trades, with open trades priced by the broker's H1 or H4 candles when they match
    the trader's own prices (server-time shifts of 0 to 3 hours are tried). Returns are time-weighted.
  - `detectors.py`: the ten detectors. Each gives a score, a sentence and trade numbers. A check that cannot be made is
    "unknown", never "clear".
  - `analysis.py`: metrics, PSR, Deflated Sharpe when several traders were looked at, verdict, score, copy allocation.
- **Verdicts.** Avoid: a critical detector at 0.7 or more, a loss above 2%, or a fall above 50%. Copy: all requirements
  met (12 months, 100 trades, 95% odds of skill, no fall above 35%), no caution, and nothing critical unknown. Otherwise
  Watch. A CSV of closed trades can reach Watch at best, because trades still open are missing from it.
- **Copy allocation:** the largest share, 20% at most, with no more than a 5% chance of costing the whole account 2% in a
  year, assuming the trader does half as well as before. It is given only for Copy.
- **Measured on made-up traders:** martingale, grid and no-stop traders were flagged above 0.8 and got Avoid on every seed
  tried. Of 300 traders with no skill, 20 (6.7%) still got Copy by luck; entering how many traders were looked at cuts
  this to at most 1 in 60. Traders right 60% of the time got Copy in 98 of 100 cases, at 55% in 68 of 100.
- **API:** `GET /v1/copy/traders`, `GET` and `DELETE /v1/copy/traders/{id}`, `POST /v1/copy/traders:import` and
  `:from-account`. **Screen:** Copy trading in the dashboard. Nothing is copied: that is T19.
- **Not built:** the eToro API (needs the user's own key), margin level (files do not hold it), exchange lists of single
  fills. The importers were tested on samples written from the known formats, not yet on real files from brokers.

## Pitfalls
- Leaderboards are survivors; the best 12-month performer often regresses — research (Apesteguia et al.) shows copying incentivises risk-taking.
- Performance fees push signal providers toward more risk.

## References
- Knowledge base: Copy trading.
