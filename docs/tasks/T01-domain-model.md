# T01 — Core domain model & configuration

**Phase:** 0 · **Depends on:** T00 · **Effort:** 2–3 days

## Goal
One shared, strictly typed vocabulary for the entire engine: symbols, contract specs, bars, ticks,
accounts, orders, positions, deals, signals, goals, permissions and risk settings.

## Why
Bugs in trading software are usually unit bugs: lots vs units, pips vs points, local vs UTC time, float
rounding. A single, well-tested model removes these at the source.

## Scope
**In:** dataclasses/pydantic models, enums, money and price helpers, unit conversions, config schema.
**Out:** persistence (T20), connectors (T02+).

## Steps
1. `core/app/domain/` with modules: `symbols.py`, `market.py`, `trading.py`, `signals.py`, `goals.py`, `permissions.py`, `risk.py`.
2. **SymbolSpec** fields: `symbol`, `canonical` (e.g. `XAUUSD` for `XAUUSD.m`, `GOLD`, `XAUUSD+`), `asset_class`
   (`fx`, `metal`, `index`, `energy`, `crypto_spot`, `crypto_perp`, `stock`), `base`, `quote`, `account_ccy`,
   `digits`, `tick_size`, `tick_value`, `contract_size`, `lot_min`, `lot_max`, `lot_step`, `margin_rate`,
   `swap_long`, `swap_short`, `swap_mode`, `trade_sessions`, `quote_sessions`, `funding_interval` (perps),
   `max_leverage`.
3. **Unit helpers** (pure functions, property-tested):
   - `price_round(price, tick_size)`; `lots_round_down(lots, step)`.
   - `value_per_point(spec, lots)` = `tick_value / tick_size × lots`.
   - `money_at_risk(spec, lots, entry, stop)` = `|entry − stop| × value_per_point`.
   - `pip_size(spec)`: 0.0001 for most FX, 0.01 for JPY quotes, 0.01–0.1 for XAUUSD (configurable; prefer points).
   - Conversion of quote-ccy P&L to account ccy via a `FxConverter` interface.
4. **Bar** (`ts_open`, `ts_close`, `o,h,l,c`, `tick_volume`, `real_volume|None`, `spread|None`, `complete: bool`).
5. **Order / Position / Deal / AccountState** mirroring broker fields plus `client_order_id` (UUID v7) for idempotency.
6. **Signal**, **OrderIntent**, **UserGoal**, **Permissions**, **RiskSettings** — exactly as ARCHITECTURE §5–6.
7. **Config**: `config.toml` schema with defaults (see T16 for risk defaults); validation errors are human-readable.
8. Money uses `Decimal` with context precision 28; prices are `Decimal` at boundaries, `float64` inside numeric arrays (documented).

## Specifications — worked examples (must be unit tests)
- EURUSD, 1 lot = 100,000 EUR, tick 0.00001, tick value $1 → 50-pip stop (0.0050) on 0.20 lots = **$100**.
- XAUUSD, 1 lot = 100 oz, tick 0.01, tick value $1 → $5.00 stop on 0.10 lots = **$50**.
- USDJPY on a USD account: pip = 0.01; value converts via current USDJPY.
- BTC/USDT spot: 0.01 BTC, stop $800 away → **$8** risk.

## Acceptance criteria
- [ ] All models have type hints, docstrings and validation.
- [ ] Unit helpers pass property tests (`hypothesis`): rounding never increases risk; lots always within [min,max] or rejected.
- [ ] Worked examples above are tests.
- [ ] No `float` money anywhere (lint rule or test that scans types).

## Pitfalls
- Broker symbol suffixes differ (`.m`, `.pro`, `#`); always map to `canonical`.
- Some brokers quote gold `tick_value` in account currency already; never assume — read from spec.
- Crypto lot steps can be 1e-8; index CFDs may have lot steps of 0.1 or 1.

## References
- Knowledge base: Risk & position sizing (lot math), Asset profiles (contract specs).
