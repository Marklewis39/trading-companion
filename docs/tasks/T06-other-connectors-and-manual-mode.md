# T06 — Other connectors (cTrader, Deriv, Alpaca/IBKR) + Manual mode

**Phase:** 6 · **Depends on:** T02 · **Effort:** 2–4 days per connector

## Goal
Extend reach to the other major API-enabled platforms and provide a **Manual mode** that makes the app useful
with *any* platform, even ones with no API.

## Steps
1. **cTrader Open API** (`connectors/ctrader/`): OAuth2 app registration, Protobuf over TCP/WebSocket
   (`ctrader-open-api` package), symbols, trendbars, spot subscription, `NewOrderReq`, `AmendPositionSLTPReq`,
   `ClosePositionReq`. Tokens stored in keychain and refreshed.
2. **Deriv** (`connectors/deriv/`): WebSocket API with API token scoped to **Read + Trade only** (reject Payments/Admin
   scopes). Support forex/synthetic indices via CFD (MT5) or multipliers per Deriv's API.
3. **Alpaca** (stocks/ETFs/crypto, US) via `alpaca-py`; paper endpoint first.
4. **Interactive Brokers** (stretch) via `ib_async` + IB Gateway.
5. **TradingView alerts in**: optional local webhook receiver (through a user-run tunnel) that turns TradingView alerts
   into `Signal`s — still passing the risk manager.
6. **Manual mode** (`connectors/manual/`):
   - Data from a public source the user selects (another connector, or a free data feed) for analysis.
   - Output: a **trade ticket** — symbol, side, order type, entry, SL, TP(s), lot size for the user's *own* account
     size and contract spec (user enters broker's contract size once), risk in money and %, expiry.
   - "I placed it" / "I skipped it" buttons and optional fill price entry so the journal and stats still work.
   - Copy-to-clipboard and QR code (to place on a phone app).

## Acceptance criteria
- [ ] Each connector passes conformance on its demo/paper environment. (Alpaca and cTrader pass on stand-in servers; a live run needs the user's own keys.)
- [ ] Deriv/Alpaca tokens with payment/withdraw scopes are rejected. (Not possible as written: see Status.)
- [x] Manual ticket lot size matches T01 worked examples.
- [x] Manual trades appear in the journal with user-entered fills.

## Pitfalls
- Never automate clicking a platform's UI (fragile, breaks terms of service).
- Webhook receivers must not open a public port on the user's PC; require a tunnel + secret.

## References
- ARCHITECTURE §2–3; earlier discussion of tiers.

## Status (20 December 2026)
**Built**
- **One platform layer** (`core/app/platforms.py`): each platform is one entry with its setup steps, its key names and a
  connect function. Each has its own practice account, journal and risk counters, so switching account size does not look
  like a loss. Limits, permissions and the emergency stop are shared.
- **Alpaca** (`connectors/alpaca/`): US shares, paper first, whole shares, stop and target sent with the order.
- **cTrader** (`connectors/ctrader/`): JSON over WebSocket, so no Protobuf package. Tokens are renewed and kept in the keychain.
- **Deriv** (`connectors/deriv/`): **prices only**, no token and no account. Trades go to the practice account.
- **Crypto** (T05) can now be chosen in the app.
- **Manual mode** (`connectors/manual/`): trade ticket with Copy and QR code, "I placed it" and "I skipped it".

**Key limits.** Alpaca keys cannot be restricted to trading, so a key with more rights cannot be recognised and refused.
Instead the connector can reach only a fixed list of addresses (`ALLOWED`), and none of them moves money. Deriv needs no key.

**Real money.** Every connector refuses to trade a real account: it is read-only.

**Not checked.** Alpaca and cTrader were reached with made-up keys only, which both refused with a clear message.

**Left out.** Interactive Brokers (a stretch goal) and TradingView alerts (they need a public address or tunnel).
