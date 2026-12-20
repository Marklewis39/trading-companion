# T16 — Risk manager & guardrails

**Phase:** 3 · **Depends on:** T01, T07, T08 · **Effort:** 5–6 days

## Goal
An independent, heavily tested component that **sizes every position** and **has the final word** on every
order — from strategies, copy trading or the user's own click. It enforces account limits and behavioural
guardrails that stop the most common ways retail traders lose money.

## Why
ESMA data: 74–89% of retail CFD accounts lose money; day-trader studies (Taiwan, Brazil) show > 97% lose
over time. Most blow-ups come from oversizing, no stops, revenge trading and correlated bets — all things software can block.

## Position sizing (default method: fixed fractional on stop distance)
```
risk_money   = equity × r                         (r default 0.5%, user range 0.1–2%, hard cap 2%)
stop_value   = |entry − stop| × tick_value / tick_size   (per 1 lot, in account ccy)
lots         = floor_to_step(risk_money / stop_value)
```
- Reject if `lots < lot_min` (tell user the stop is too wide for their capital) — never round **up**.
- ATR-based stop sanity: stop distance must be ≥ 0.5×ATR(14) (noise) and ≤ 5×ATR (unless strategy declares otherwise).
- Volatility targeting option for momentum strategies (S2).
- Leverage only affects margin: reject if required margin > 30% of free margin or margin level would drop below 300%.
- **Perpetuals:** stop must be at least 50% of the distance to liquidation price closer than liquidation (isolated margin).

## Account limits (defaults; user can make stricter freely, looser only with 24-h delay)
| Limit | Default |
|-------|---------|
| Risk per trade | 0.5% (max 2%) |
| Total open risk ("heat") | 3% |
| Correlated heat (ρ > 0.7 group) | 1.5% — combined risk = √(Σ rᵢ² + 2Σ ρᵢⱼ rᵢ rⱼ) |
| Daily loss lock (equity incl. open P&L) | 3% → no new trades until next day |
| Weekly loss lock | 6% |
| Max drawdown from peak | 15% → switch to paper, require user review |
| Max open positions | 5 |
| Max trades per day | 6 |
| Cooldown after 2 consecutive losses | 60 min (no new entries) |
| News window | from T08 |
| Spread filter | block if spread > 3× rolling median or > 20% of stop distance |
| Weekend | warn on holding FX/metals/index positions over weekend; optional auto-flatten Fri 20:00 UTC |

## Behavioural guardrails
- **Stops required** on every order (can only be disabled per-account with a scary confirmation).
- Stops can be **tightened, never widened** after entry (except by a strategy's declared trailing logic).
- **No martingale / no averaging down**: reject adding to a losing position or increasing size after a loss beyond base size.
- Risk-increase settings take effect after **24 hours**; risk decreases immediately.
- **Kill switch**: one button (and hotkey) → cancel all pending orders, optionally close all positions, disable auto mode.
- Pause when live drawdown exceeds simulated 95th percentile (T14 live monitor).

## Options added from the YouTube course review
- **Max losing trades per day** (default 3, V5) — independent of the % daily loss lock.
- **Risk step-down**: after N consecutive losses (default 2) halve risk per trade until a winner or the next day (V5); never step *up* automatically.
- **Beginner preset**: max 1–2 trades/day (V4), D1/H4 only, 0.25% risk.
- **Exotic-pair warning** (e.g. USD/KES, USD/ZAR): extra spread check and UI warning (V4).
- **Minimum stop distance** ≥ max(2 pips, 3× current spread) so spread alone can't stop the trade (V5).
- Videos recommending 1–3% risk per trade are noted, but defaults stay evidence-based (0.5%, cap 2%).

## Options added from the risk-management video review (videos 6–9)
- **Max open trades shown in plain words**: `floor(heat_cap ÷ risk_per_trade)` ("With 0.5% per trade and a 3% cap you can hold 6 trades"), from V6.
- **Minimum planned R:R** gate (user option, default 1.5, range 1–3). The ticket shows the **breakeven win rate after costs**: `1 ÷ (1 + R_net)`, where R_net subtracts spread/commission in R from the reward and adds them to the risk (V6, V9).
- **Pip/tick value from contract spec only**: tick value × (stop ÷ tick size) × FX conversion to account currency. Never use a hard-coded "$10 per standard lot" table (V7). Unit tests cover USDJPY, EURGBP, XAUUSD, an index CFD and a crypto contract, plus a case where nearest-rounding would exceed the risk budget (must round **down**).
- **Small-account mode** (V8): if the minimum lot at the structural stop exceeds the allowed risk, reject with an explanation and offer safe alternatives (cent/micro account, smaller-contract symbol, skip, paper). Never suggest raising risk %.
- **Stage A / Stage B sizing** (V9): fixed % risk until the strategy has passed T14 and live incubation. Only then can the user enable **setup-quality scaling** (0.5×–1.5× base risk, capped at the hard cap and Kelly limit).
- **Stop discipline metric**: any closed trade with realised R < −1.1 (configurable) raises a "stop not honoured / slippage" event to T20 and counts toward a weekly health score.

## Checks added from the Jarvis code review
*(From the review of the Jarvis bot files, 2026-12-09.)*
- **Report every failing check, not just the first.** `RiskDecision` carries `reasons: list[RejectReason]` (code + plain-language text + values). The UI shows all of them ("Skipped: spread too wide vs stop; daily trade limit reached"), and T20 counts each reason separately.
- **Cost-to-reward limit**: reject if round-trip costs (spread + commission + expected slippage, plus swap if the expected hold crosses rollover) exceed **25% of the planned reward** (user range 10–40%).
- **Spread-to-stop limit**: reject if the current spread > **15% of the stop distance**. This works alongside the existing "minimum stop ≥ max(2 pips, 3× spread)" rule; both apply.
- **Stop-distance sanity bounds**: reject if the stop is < 0.05% or > 5% of price (per-asset defaults; crypto upper bound 10%), or < the broker's `trade_stops_level`. Such stops usually mean bad data or a bug.
- **Never round size up to the minimum lot.** If the minimum lot would exceed the allowed risk, reject the trade (small-account mode explains why). Jarvis rounds up and accepts up to 4% risk; we don't.
- **Cent accounts**: if T03 detects a cent account (USC/EUC), all money values are converted to the real currency for limits, sizing and display, and the onboarding small-account explainer recommends it for balances under ~$500.

## Steps
1. `risk/sizing.py`, `risk/limits.py`, `risk/correlation.py` (rolling 60-day correlations of daily returns), `risk/guardrails.py`, `risk/killswitch.py`.
2. `RiskManager.evaluate(signal|manual_intent, account_state) -> Approved(OrderIntent) | Rejected(reasons[])`; reasons are plain language.
3. Persist limit counters (daily P&L, streaks) so restarts can't reset them.
4. Property tests: no approved order can ever exceed any limit, for random account states and signals.

## Acceptance criteria
- [ ] Worked sizing examples (T01) pass; XAUUSD $10k equity, 0.5% risk, $8 stop → 0.06 lots.
- [ ] Property tests: zero limit violations in 100k random scenarios.
- [ ] Restart mid-day keeps daily loss lock.
- [ ] Kill switch closes everything on paper broker within 2 s.

## Pitfalls
- Equity (not balance) must drive daily loss limits — open losses count.
- Correlated pairs (EURUSD & GBPUSD, XAUUSD & XAGUSD, NAS100 & BTC lately) silently multiply risk.

## References
- Knowledge base: Risk, simulation & psychology; Asset profiles (correlations, perps).

## Status (v1 build)
Code: `core/app/risk/` — `manager.py` (`RiskManager.evaluate(TradeRequest, MarketContext) -> RiskDecision`, every
failing check reported with a plain reason), `costs.py` (round-trip costs, break-even win rate), `correlation.py`
(60-day measured ρ with a default table, combined-risk formula), `ledger.py` (SQLite-persisted counters, NY-close
trading day, 24-h delay on risk increases), `guardrails.py` (tighten-only stops, Friday flatten, realised R),
`killswitch.py`. New settings in `app/domain/risk.py`; `beginner_settings()` and `max_open_trades_text()`.

- [x] XAUUSD $10k, 0.5%, $8 stop → 0.06 lots; USDJPY, EURGBP, US500, BTC sizes from contract specs; round-down case.
- [x] 100,000 random scenarios (`TC_RISK_SCENARIOS=100000`): zero limit violations (2,898 approved and checked).
      The normal test run uses 3,000.
- [x] Restart mid-day keeps the daily loss lock.
- [x] Kill switch closes 4 positions and cancels 1 order on the paper broker in < 2 s.
- [ ] Pause when live drawdown exceeds the simulated 95th percentile: needs T14's live monitor.
- [ ] Volatility targeting for momentum strategies: with T12 (S2).
- Correlated-heat default changed from 2% to 1.5% to match this spec.
