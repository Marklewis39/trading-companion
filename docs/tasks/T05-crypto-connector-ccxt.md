# T05 — Crypto connector via CCXT

**Phase:** 1 · **Depends on:** T02 · **Effort:** 4–5 days

## Goal
One adapter that supports spot and perpetual futures trading on 100+ crypto exchanges (Binance, Bybit, OKX,
KuCoin, Bitget, …) through `ccxt` (async), with first-class support and tests for Binance and Bybit.

## Steps
1. `connectors/ccxt/` generic adapter + per-exchange quirks files (`binance.py`, `bybit.py`).
2. **Key safety check:** on connect, call the exchange's API-key permission endpoint where available
   (Binance `GET /sapi/v1/account/apiRestrictions`; Bybit `GET /v5/user/query-api`). If withdrawals are
   enabled → **refuse** and tell the user to create a trade-only key. Recommend IP whitelisting.
3. **Markets → SymbolSpec:** `load_markets()`; precision (`amount`, `price`), limits, contract size, `linear/inverse`,
   settle currency, maker/taker fees, funding interval.
4. **Data:** `fetch_ohlcv` paginated with rate limits (`enableRateLimit=True`); live via `ccxt.pro` WebSockets
   (`watch_ohlcv`, `watch_ticker`, `watch_orders`, `watch_positions`) with REST fallback.
5. **Trading:** market/limit orders, `reduceOnly`, stop-loss/take-profit (exchange-native where supported,
   otherwise app-managed with a server-side stop as backup), `clientOrderId` for idempotency.
6. **Perpetuals:** set margin mode (isolated by default) and leverage per symbol before first trade; read funding
   rate and next funding time; compute liquidation price and enforce the **liquidation buffer rule**: stop-loss
   must sit well inside the liquidation price (see T16).
7. **Derived data for analysis:** funding rate history, open interest (where available) exposed to the analysis engine.
8. **Testnets:** Binance and Bybit testnet configs for CI-adjacent manual testing.

## Acceptance criteria
- [ ] Conformance suite passes on Binance and Bybit testnets (spot + USDT-perp).
- [ ] Keys with withdrawal permission are rejected (test with mocked permission endpoint).
- [ ] Rate-limit errors back off without losing orders.
- [ ] USDT-quoted P&L converted to the user's chosen reporting currency.

## Pitfalls
- Exchange-specific order params differ wildly; keep quirks isolated.
- Minimum notional limits (e.g. $5–10) reject tiny orders — validate before sending.
- Never default to cross margin; isolated limits damage to one position.
- Treat USDT as ≈$1 but monitor its price; show a warning if it deviates > 0.5% (depeg risk).

## References
- Knowledge base: Asset profiles (crypto: funding, liquidations, USDT risk).
