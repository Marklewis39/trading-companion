# T03 — MT5 connector (HFM, Exness, XM, IC Markets, …)

**Phase:** 1 · **Depends on:** T02 · **Effort:** 4–6 days

## Goal
Full read + trade support for any broker's MetaTrader 5 account through the official `MetaTrader5` Python
package, passing the connector conformance suite on an HFM demo account.

## Why
MT5 is the single connector with the biggest reach: forex, gold, indices, energies and stock CFDs at
hundreds of brokers, including HFM.

## Scope
**In:** terminal discovery/launch, login, symbol specs, history, live bars, trading, account history,
multi-account support. **Out:** MT4 (T04), MQL5 EA mode for Mac/VPS (optional stretch).

## Steps
1. **Terminal management**
   - Find installed terminals (`%ProgramFiles%\*\terminal64.exe`, `%APPDATA%\MetaQuotes\Terminal\*`); let user pick.
   - `mt5.initialize(path=..., login=..., password=..., server=..., portable=?)`; one Python process per terminal
     (the package binds to one terminal per process) → run each account in a **worker subprocess** with IPC.
   - Detect "Algo Trading" disabled and show the user how to enable it.
2. **Symbol specs**: `symbols_get()` → map `trade_contract_size, trade_tick_size, trade_tick_value, volume_min/max/step,
   digits, swap_long/short, swap_rollover3days, trade_mode, filling_mode, trade_stops_level, trade_freeze_level`
   into `SymbolSpec`. Auto-detect canonical names (strip suffixes; map `GOLD`→`XAUUSD`, `US30`/`DJ30`→`US30`).
3. **Time zone**: MT5 server time is broker-specific (often GMT+2/+3 with US DST). Derive offset by comparing
   latest tick time with UTC now; store bars in UTC. Unit-test DST transitions.
4. **History**: `copy_rates_range` chunked (max ~100k bars per call); drop the still-forming last bar.
5. **Live**: poll `copy_rates_from_pos(symbol, tf, 0, 2)` every second per subscribed symbol/timeframe; emit a bar
   when `bar[0]` closes; ticks via `symbol_info_tick` for the UI. *Updated 2026-12-20:* `ticks_since` reads every tick
   the terminal recorded since the last read (`copy_ticks_from`); `forming_bar` gives the unfinished candle for display
   only. See [the real-time feed study](../studies/realtime-feed.md).
6. **Trading**: `order_send` with `TRADE_ACTION_DEAL` / `PENDING` / `SLTP` / `REMOVE`; choose filling mode from
   `symbol_info.filling_mode` (FOK/IOC/RETURN); set `magic` = app id, `comment` = short `client_order_id`.
   Validate stops against `trade_stops_level`. Handle retcodes → error taxonomy (10004 requote, 10006 reject,
   10013 invalid request, 10014 invalid volume, 10016 invalid stops, 10019 no money, 10018 market closed, …).
7. **Idempotency**: before re-sending after a timeout, search `orders_get/positions_get/history_deals_get` by comment.
8. **Account history** (`history_deals_get`) for journal reconciliation and copy-trading analysis of the user's own account.
9. **Investor-password mode** (read-only) — used by T18 to analyse another trader's account with permission.

## Additions from the Jarvis code review
- **Cent account detection**: from `account_info().currency` (USC, EUC) or the server/account name. Set `money_divisor = 100` and expose `real_currency`. All balances, P&L and risk values passed to the core are in the real currency. Unit tests use a USC fixture.
- **Close using broker truth**: when a position disappears (closed by a server-side SL/TP or manually), the realised P&L, exit price and close reason come from `history_deals_get`, never from candles. Never send a close for a position that no longer exists.

## Acceptance criteria
- [ ] Passes conformance suite on an HFM **demo** MT5 account and one other broker's demo.
- [ ] Symbol suffix mapping covers HFM, Exness, XM, IC Markets naming.
- [ ] Bars are UTC and correct across a DST change (test with recorded data).
- [ ] Never places an order without SL unless the user explicitly disabled that guardrail.
- [ ] Two accounts on two terminals run simultaneously.

## Pitfalls
- `MetaTrader5` only works on Windows with the terminal running and logged in.
- Hedging vs netting accounts behave differently (`account_info().margin_mode`).
- Some brokers reject SL/TP on market orders for certain fill modes — fall back to send-then-modify.
- `trade_tick_value` can be wrong (HFM: 11 of 26 symbols). `spec()` compares it with `order_calc_profit` and uses the calculated value
  when they differ by more than 2%.
- Prices and stops must be rounded to `digits`/tick size or the order is rejected.

## References
- Knowledge base: Asset profiles (HFM, contract specs, sessions).
