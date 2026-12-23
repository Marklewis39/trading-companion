# Build Tasks — Index

Each task is one file. Every file has the same sections: **Goal, Why, Scope, Steps, Specifications,
Acceptance criteria, Tests, Pitfalls, References**. A task is *done* only when every acceptance
criterion is ticked and its tests pass in CI.

Read first: [`../ARCHITECTURE.md`](../ARCHITECTURE.md) and the knowledge base
[`../../reports/Trading bot knowledge base.md`](../../reports/Trading%20bot%20knowledge%20base.md).

| ID | Task | Phase | Depends on |
|----|------|-------|-----------|
| [T00](T00-project-setup.md) | ✅ Project setup, tooling (CI workflow waits for a GitHub repo) | 0 | — |
| [T01](T01-domain-model.md) | ✅ Core domain model & config | 0 | T00 |
| [T02](T02-connector-interface-and-paper-broker.md) | ✅ Connector interface + paper broker | 0 | T01 |
| [T03](T03-mt5-connector.md) | ✅ MT5 connector, passes live tests on a demo account; reads every tick, ten times a second (still to do: watch it during market hours; a second broker's demo; several accounts at once comes with T21) | 1 | T02 |
| [T04](T04-mt4-bridge.md) | 🟡 MT4 bridge: helper for MetaTrader 4 and client over files, no DLLs and no open port; tested on a stand-in terminal (still to do: compile and run it in a real MetaTrader 4 demo) | 6 | T02, T03 |
| [T05](T05-crypto-connector-ccxt.md) | ✅ Crypto connector via CCXT, spot + USDT perpetuals; tested on a fake exchange and live Binance/Bybit public data (still to do: testnet trading run, needs your trade-only testnet keys) | 1 | T02 |
| [T06](T06-other-connectors-and-manual-mode.md) | 🟡 Platform choice in the app; Alpaca, cTrader, Deriv prices and Manual mode with trade tickets (still to do: a run with your own Alpaca and cTrader demo keys; Interactive Brokers and TradingView alerts left out) | 6 | T02 |
| [T07](T07-market-data-service.md) | ✅ Market data service, sessions, symbol registry; 5 yrs BTCUSDT live-tested, MT5 history live-tested (still to do: live Dukascopy check, its server refused requests) | 1 | T02 |
| [T08](T08-economic-calendar-news-filter.md) | 🟡 Economic calendar, news & event risk: all parts built. Calendar windows + fail-closed now wired into the risk manager; event-sensitive strategies paused around Tier-1 news; headlines (central banks, GDELT, Alpaca, Massive, CryptoPanic) tagged by Claude or keyword rules; shock detector checked on real MT5 payrolls days; UI strip, headlines, news toasts, News sources settings. Still to do: real-API tagging check, a day of live feeds | 1 / 3 | T07 |
| [T09](T09-indicator-library.md) | ✅ Indicator library; checked against published formulas, batch = live, 1M bars × 20 indicators < 2 s (still to do: TradingView golden exports, see docs/indicators/GOLDEN.md) | 1 | T07 |
| [T10](T10-market-structure-and-patterns.md) | ✅ Market structure, S/R, SMC features, patterns: every detector replay-tested for no repainting, FVGs identical to `smartmoneyconcepts`, plain-language chart reading in plans and boxes on the MT5 overlay; pattern study on XAUUSD, EURUSD, US30, BTCUSDT finds no standalone edge | 1 | T09 |
| [T11](T11-regime-and-multi-timeframe.md) | ✅ Regime detection & multi-timeframe context: trend/range/choppy with hysteresis, volatility state, forward-only HMM, bias/setup/entry stacks read from closed bars only; plain-language market sentence in plans and on every watched market; study shows volatility state predicts volatility, trend labels are not an edge alone | 1 | T09, T10 |
| [T12](T12-strategy-framework-and-library.md) | ✅ Strategy framework & built-in library: 17 strategies (S1-S14, N1-N3) with cards, causal context, regime gate, ensemble that says "no trade" on conflict, Trading Plan backend; unapproved strategies can only paper-trade; plans and the Learn tab show what the library says | 2 | T11 |
| [T13](T13-backtesting-engine.md) | ✅ Backtesting engine with real costs: the live risk manager, execution engine and paper broker over history (fills at the next open); spread, slippage, commission, swaps; numba fast path that matches the event engine; buy-and-hold and 100 random-entry benchmarks; look-ahead canary; plain-language HTML/JSON reports; CLI, API and "Test on history" in the panel | 2 | T07, T12 |
| [T14](T14-validation-lab.md) | ✅ Validation lab & approval gate: walk-forward, locked kept-back test, costs x2, random entries, Deflated Sharpe, PBO, plateau, related markets, paper band, news sensitivity; trial registry nothing can skip; per-market approvals with 6-month expiry; live monitor sends breaches back to paper; report card in the panel | 2 | T13 |
| [T15](T15-monte-carlo-goal-planner.md) | ✅ **Monte Carlo goal planner**: goal odds, ranges and the best risk per trade from out-of-sample trades; gambler's-ruin check within 2 points; never sizes up a losing strategy; 5k paths × 200 trades × 39 sizes in 0.2 s | 3 | T13, T16 |
| [T16](T16-risk-manager.md) | ✅ Risk manager & guardrails; 100k random scenarios with zero limit breaks, kill switch < 2 s on paper (live-drawdown vs simulation pause: done in T14) | 3 | T01, T07, T08 |
| [T17](T17-execution-engine.md) | ✅ Execution engine & permission modes; chaos test (lost answers, disconnects) never double-fires or leaves a trade without a stop (still to do: live MT5 adoption check, approval cards in UI with T22/T29) | 4 | T16 |
| [T18](T18-copy-trading-analytics.md) | ✅ Copy-trading analytics & danger detection: MT4/MT5 reports, Myfxbook and CSV imports or the open MT5 account; ten danger checks, skill-versus-luck odds, Copy/Watch/Avoid with reasons (still to do: real broker files) | 7 | T13 |
| [T19](T19-copy-trading-copier.md) | ✅ Copier engine: follows the trader open in MT5 in the paper account, with sizing modes, late-price guards, loss limit and danger watch (still to do: a live trader during market hours; real accounts not built) | 7 | T17, T18 |
| [T20](T20-journal-audit-notifications.md) | ✅ Journal, hash-chained audit log, analytics + weekly review, notifications (still to do: real apprise channels, setup snapshots, missed-winner replay, Excel export) | 4 | T01 |
| [T21](T21-local-api-and-security.md) | ✅ Local API server & security: loopback only, tokens + scopes, extension pairing, Host/Origin checks, write-only key vault, live stream (still to do: TS client generation with T29, orjson advisory via ccxt) | 4 | T17, T20 |
| [T22](T22-desktop-app-ui.md) | 🟡 **Full dashboard** (second window): Home, Markets with "why is it moving", Chart with overlays, Ideas with the trade ticket, Planner, Positions (tighten/partial close), Strategies, Journal with notes and replay; kill switch on every screen; usability test and Tauri CPU/memory still to measure | 5 | T21 |
| [T23](T23-onboarding-permissions-settings.md) | 🟡 Onboarding, permissions, settings UX: light version done (wizard, real launcher with MT5, permissions list, safe-defaults reset, go-live phrase); still to do: notifications/Telegram step, trading-plan step, connect guides with screenshots, usability test | 5 | T22 |
| [T24](T24-browser-extension.md) | ✅ Browser extension overlay | 6 | T21, T22 |
| [T25](T25-packaging-updates-vps.md) | ✅ Windows installer, system check, backup and restore, server mode (still to do: automatic updates, code signing, a try on a clean PC and a rebooted server) | 8 | T22 |
| [T26](T26-testing-and-go-live.md) | ✅ Testing strategy & go-live checklist (still to do: a run on your own demo account, and sessions with new users) | 8 | all |
| [T27](T27-prediction-and-probability-model.md) | ✅ **Prediction layer**: volatility, meta-labelling, calibrated probabilities; 80% ranges held 79–80% on EURUSD, XAUUSD, US30, BTCUSDT; probabilities shown as bands with breakeven; ideas below breakeven skipped | 2–3 | T12, T13, T14 |
| [T28](T28-trade-planner-and-pre-trade-simulation.md) | ✅ **Trade Planner & pre-trade simulation** (main user flow): fill, simulate, verdict, suggestions, paper + journal; gambler's-ruin check passes, 10k×500 < 1.5 s (still to do: API with T21, screen with T29; strategy odds added in T27) | 2 | T01, T02, T07, T16 |
| [T29](T29-companion-panel-and-mt5-overlay.md) | 🟡 Compact companion panel & MT5 on-chart overlay: panel UI, Tauri window and overlay indicator done (overlay verified live on MT5 demo; still to do: usability test) | 2 | T21, T28 |
| [T30](T30-learn-mode-and-coaching.md) | ✅ **Learn mode & coaching**: tap-to-explain on every number (automated check), plain-English mode, 11 lessons with quizzes, trade debriefs, weekly coach, behaviour flags, paper challenges, beginner 14-day paper period | 4 | T20, T28, T29 |

## Build order for version 1 (personal use)
The Phase column above is the original numbering. For v1 the order is (see ARCHITECTURE §11):
1. **Foundation:** T00 → T01 → T02
2. **See the market:** T03 (MT5) · T05 (crypto) · T07 · T09 · T08 part A
3. **First usable app:** T16 → T28 → T17 → T20 → T21 → T29 → T23 (light)
4. **Intelligence:** T10 · T11 · T12 · T13 · T14 · T27 · T15
5. **Learn & polish:** T30 · T22 (full dashboard) · T08 parts B–E
6. **Later (wider scope):** T04 · T06 · T24 · T18 · T19 · T25
7. **Always:** T26

## Conventions for every task
- Python: 3.12, `uv`, `ruff`, `mypy --strict`, `pytest`. TypeScript: strict mode, `eslint`, `vitest`.
- Money = `Decimal`; time = timezone-aware UTC; never use local time internally.
- No feature reads a bar that has not closed (lookahead ban) — enforced by tests.
- Every user-facing number has a plain-language explanation (tooltip or "What does this mean?").
- Every decision the app makes is written to the audit log with its reason.
