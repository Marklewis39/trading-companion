# T02 — Connector interface & paper broker

**Phase:** 0 · **Depends on:** T01 · **Effort:** 3–4 days

## Goal
Define the `BrokerConnector` contract every platform adapter implements, a reusable conformance test
suite, and a **paper broker** that simulates fills realistically so the whole app can run without real money.

## Why
The plug-in design is what lets the app support "as many platforms as possible". The paper broker is the
default for every new user and the safety net for every new strategy.

## Scope
**In:** `Protocol`, capability flags, error taxonomy, connector registry, conformance tests, paper broker.
**Out:** real platform adapters (T03–T06).

## Steps
1. `core/app/connectors/base.py`: `BrokerConnector` (ARCHITECTURE §5), `Capability` enum
   (`MARKET_DATA, HISTORY, STREAMING, TRADING, HEDGING, NETTING, MODIFY_SLTP, PARTIAL_CLOSE, ACCOUNT_HISTORY`).
2. **Error taxonomy**: `ConnectionLost`, `AuthFailed`, `MarketClosed`, `InsufficientMargin`, `InvalidVolume`,
   `InvalidStops`, `PriceChanged/Requote`, `RateLimited`, `PermissionDenied`, `Unknown`. Each adapter maps native codes to these.
3. **Registry**: adapters register by id; config lists enabled accounts → connector instances.
4. **Reconnect policy** (shared helper): exponential back-off 1s→60s with jitter; health heartbeat every 10s.
5. **Conformance suite** `tests/connectors/conformance.py`: any connector passes it with a fixture account
   (paper for CI; demo accounts manually). Checks: spec discovery, bar completeness & UTC, idempotent place
   (same `client_order_id` twice → one order), SL/TP modify, partial close, history reconciliation.
6. **Paper broker** (`connectors/paper/`):
   - Price source: any other connector's data or recorded Parquet bars (replay mode).
   - Fills: market orders at next tick/bar open ± **spread** (from data or spec default) + **slippage model**
     (configurable: fixed points, or % of ATR, larger in news windows).
   - Stops/limits filled when touched; gaps fill at the gap price (worse), never at the stop price.
   - Commissions per lot/side, swaps at rollover (triple Wednesday for FX/metals), funding every 8h for perps.
   - Margin and stop-out (e.g. 50% margin level) simulated.
   - Netting vs hedging mode selectable.
   - State persisted in SQLite so paper accounts survive restarts.

## Acceptance criteria
- [ ] Paper broker passes the conformance suite.
- [ ] A gap through a stop is filled at the gap price (test).
- [ ] Triple-swap Wednesday and perp funding tested.
- [ ] Placing the same `client_order_id` twice never duplicates (test).
- [ ] Adapter authoring guide `docs/connectors/HOWTO.md` written.

## Pitfalls
- Don't let the paper broker be optimistic: fills at mid price or ignoring spread produce fake profits.
- Weekend gaps in FX/metals/indices must be modelled; crypto trades 24/7.

## References
- Knowledge base: Evidence & backtesting (costs), Asset profiles (swaps, funding).
