# T04 — MT4 bridge (MQL4 Expert Advisor + Python client)

**Phase:** 6 · **Depends on:** T02, T03 · **Effort:** 5–7 days

## Goal
Let the app read data from and trade on MetaTrader 4 accounts (still common at HFM and many brokers) through
a small Expert Advisor that relays commands between the terminal and the core.

## Why
MT4 has no external API. A bridge EA is the standard, broker-approved way to automate it.

## Scope
**In:** MQL4 EA, transport, JSON protocol, Python client implementing `BrokerConnector`, installer helper.
**Out:** strategy logic inside MQL (all decisions stay in the core).

## Steps
1. **Transport:** ZeroMQ via the `mql-zmq` library (REQ/REP for commands, PUB for ticks/bars), on `127.0.0.1` only.
   Fallback transport: file-based queue in `MQL4/Files/` for brokers that block DLLs.
2. **Protocol (JSON, versioned):**
   - Commands: `HELLO`, `SYMBOLS`, `BARS{symbol,tf,from,count}`, `ACCOUNT`, `ORDERS`, `HISTORY{from,to}`,
     `OPEN{client_id,symbol,side,lots,price?,sl,tp,slippage}`, `MODIFY`, `CLOSE{ticket,lots?}`, `PING`.
   - Every response: `{ok, code, message, data, server_time}`.
3. **EA (`bridges/mt4/TradeBridge.mq4`):**
   - `OnInit` opens sockets; `OnTimer` (100 ms) processes command queue — never block `OnTick`.
   - Uses `OrderSend/OrderModify/OrderClose` with retries for requotes; maps `GetLastError()` to the taxonomy.
   - Writes `client_id` into the order comment and uses a magic number.
   - Publishes closed bars for subscribed symbols/timeframes and a heartbeat every second.
4. **Python client (`connectors/mt4/`):** implements `BrokerConnector`; detects heartbeat loss → `ConnectionLost`.
5. **Installer helper:** copies `.ex4` + DLLs into the terminal's `MQL4` folder, shows the user how to attach the EA
   and tick "Allow DLL imports" / "Allow live trading" (screenshots in the UI).
6. MT4 history is limited to what the terminal has downloaded: provide a "load more history" helper (scroll/`ArrayCopyRates`).

## Acceptance criteria
- [ ] Passes conformance suite on an HFM MT4 demo. (Passes on the stand-in terminal; no MetaTrader 4 was available.)
- [ ] Survives terminal restart and network drop (auto-reconnect, no duplicate orders). (Tested on the stand-in terminal only.)
- [x] Protocol version mismatch produces a clear message asking to update the EA.
- [x] Bridge refuses connections from anything but localhost: it uses files, so there is no port to connect to.

## Pitfalls
- MT4 is single-threaded per chart; long operations freeze the EA — keep handlers tiny.
- Some brokers disallow DLLs → file transport fallback.
- MT4 lot/price rounding identical to MT5 rules (`MarketInfo(MODE_LOTSTEP)` etc.).

## References
- ARCHITECTURE §3, T02 conformance suite.

## Status (20 December 2026): built, not yet run in a real MetaTrader 4
- **Files, not ZeroMQ.** `mql-zmq` needs third-party DLLs, which some brokers forbid and which would run with full rights
  inside the terminal. The fallback in step 1 became the only transport. How it works: `bridges/mt4/README.md`.
- **Helper:** `bridges/mt4/MQL4/Experts/TradeBridge.mq4`. Retries requotes three times, never a timeout, because the order may
  have gone through.
- **Client:** `core/app/connectors/mt4/`. `Mt4Api` speaks like the `MetaTrader5` Python package, so the MT5 connector's
  logic (demo check, stops, order identity, reconciliation) is reused.
- **Part closes:** MT4 gives the rest of an order a new number. The app keeps showing the first one.
- **Install:** "Test the connection" in the app copies the helper into each MetaTrader 4 and compiles it.
- **Differences from the steps:** no published bars (the app asks for them), no screenshots in the setup screen.
- **MT4's limits:** price times to the second, no tick history, no spread in old candles, and only the history shown
  in the Account History tab.
- **Tests:** `core/tests/connectors/test_mt4.py` (conformance suite, lost answers, restart, expired questions, part closes).
