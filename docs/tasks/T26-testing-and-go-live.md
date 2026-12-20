# T26 — Testing strategy & go-live checklist

**Phase:** 8 · **Depends on:** all · **Effort:** ongoing; 4–5 days for the harness

## Goal
Prove the app is correct and safe before any real money is involved, and define the exact steps from paper
to live trading.

## Test pyramid
| Level | What | Tools |
|-------|------|-------|
| Unit | Domain math, indicators (golden values), detectors, sizing | pytest, hypothesis |
| Property | Risk manager never violates limits; batch == streaming; no repainting | hypothesis |
| Replay | Lookahead canary; live-vs-backtest equivalence on recorded data | custom harness |
| Conformance | Each connector vs the shared suite | T02 suite on paper/demo |
| Chaos | Disconnects, timeouts, duplicate acks, partial fills, price gaps, broker restarts | fault-injecting paper broker |
| Integration | Core + API + UI flows | Playwright (desktop via Tauri driver) |
| Usability | Novice users complete key tasks | moderated sessions |
| Security | Token auth, secret leakage, dependency audit | pytest, pip-audit, pnpm audit |

## Shadow mode
Before auto-trading a strategy on a real account, run it in **shadow**: signals and simulated orders computed on live data
in parallel with real broker prices; compare to what paper/live would have done (slippage, rejected orders).

## Go-live checklist (per account × strategy)
1. [ ] Strategy approved in the validation lab (T14) for this symbol/timeframe/cost profile.
2. [ ] ≥ 30 days paper/shadow with results inside the Monte Carlo 5–95% band.
3. [ ] Connector conformance passed on this broker's demo.
4. [ ] Risk limits reviewed by the user; daily loss lock tested.
5. [ ] Kill switch tested on this account (demo).
6. [ ] Notifications reach the user's phone.
7. [ ] Start live with **minimum size** (≤ 0.25% risk) for the first 20 trades; then step up only via the 24-h delay.
8. [ ] Weekly review scheduled; auto-downgrade monitor enabled.

## Failure-mode tests added from the Jarvis code review
These are the mistakes found in the reviewed bot, turned into tests our bot must pass:
- **Broker server time ≠ UTC**: news windows and the weekend cut-off fire at the correct UTC time on a GMT+3 broker fixture.
- **Spot crypto without an exchange-side stop**: forbidden. Kill the core process mid-trade on a testnet and confirm the exchange still holds a stop (stop-loss or OCO order).
- **Broker closes the trade first**: a server-side SL hit while the app is offline. On restart, the journal shows the broker's exit price and P&L, and no duplicate close is sent.
- **Min-lot round-up**: a $50 account with a wide stop is rejected, not sized at the minimum lot.
- **Proxy data**: a backtest or paper run on a different instrument from the one traded (e.g. gold futures for spot XAUUSD) is blocked with an error.

## Acceptance criteria
- [x] CI runs unit, property, replay and chaos suites on every PR; coverage ≥ 85% in `risk/`, `execution/`, `domain/`.
- [x] Release checklist template in `docs/RELEASE.md`.
- [x] Go-live checklist enforced in-app (auto mode stays locked until items 1–6 are done).

## Status (20 December 2026)
Built: the in-app checklist (`app/golive.py`), the test on a demo account (`app/broker_test.py`), shadow mode
(`app/execution/shadow.py`), phone alerts (`app/api/alerts.py`), strategies that run by themselves (`app/autopilot.py`),
orders that survive a restart (`app/execution/store.py`) and the failure-mode tests (`tests/golive`). Coverage of `risk/`,
`execution/` and `domain/` is 93%. The workflow is `.github/workflows/ci.yml`; it has not run on GitHub yet.

Not done: "kill the process on a crypto testnet" runs against a simulated exchange, because it needs your testnet keys;
end-to-end tests through the Tauri window; moderated sessions with new users.

## References
- Knowledge base: Evidence & backtesting; Risk (guardrails).
