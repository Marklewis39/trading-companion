# T17 — Execution engine & permission modes

**Phase:** 4 · **Depends on:** T16 · **Effort:** 5–6 days

## Goal
Turn approved `OrderIntent`s into real orders safely and exactly once, according to the user's chosen
autonomy level, and keep the app's view of positions identical to the broker's.

## Autonomy levels
| Mode | Behaviour |
|------|-----------|
| **Paper** (default for new users) | Orders go to the paper broker only. |
| **Suggest** | Notification + trade ticket; nothing sent. |
| **Approve** | Pending approval card in app/extension/phone notification; expires after 120 s (configurable) or if price moves > 0.25×ATR from planned entry; on approve, re-run risk checks with fresh prices then send. |
| **Auto** | Sent immediately within limits. Unlocked only after 30 days paper with results inside the simulated band, or explicit override typed by the user ("I understand the risks"). |

Modes are set per account **and** per strategy (e.g. S1 auto, S8 suggest-only).

## Order state machine
`CREATED → RISK_APPROVED → (AWAITING_APPROVAL) → SENDING → ACKED → PARTIALLY_FILLED → FILLED → CLOSED`
plus `REJECTED`, `EXPIRED`, `CANCELLED`, `UNKNOWN` (timeout → reconcile).
- `client_order_id` generated at CREATED; all retries reuse it.
- On timeout: query broker by client id before any resend (never double-fire).
- Market orders send SL/TP attached; if the platform rejects attached stops → place then immediately modify; if modify fails → close the position (no naked trades).

## Reconciliation loop (every 5 s + on reconnect)
- Compare app positions/orders with broker; adopt externally opened positions as "manual" (visible, risk-counted);
- detect closed-by-broker (SL/TP/stop-out) and write deals to the journal;
- mismatch that can't be explained → alert + pause auto mode.

## Trade management
- Trailing stops (chandelier, ATR, structure) computed in the core on bar close and pushed as SL modifications (never only virtual).
- Partial take-profits (e.g. 50% at 1R, move stop to breakeven + costs).
- Time stops (exit if not in profit after N bars, per strategy).

## Pre-send audit (last check before any order leaves the app)
*(From the review of the Jarvis bot files, 2026-12-09.)*
Runs after the risk manager approves and immediately before `place()`. Any failure cancels the order and logs the reason.
1. **Fresh data**: the latest tick is ≤ 10 s old (live) and the signal's bar closed ≤ 2 bars ago on its timeframe.
2. **Price hasn't run away**: |current price − signal entry| ≤ 0.5 × stop distance (configurable). For limit orders, the limit is still on the correct side of the market.
3. **Geometry**: stop and target are on the correct sides of the *fill* price (ask for buys, bid for sells) and respect `trade_stops_level` / `freeze_level`.
4. **Numbers are sane**: no NaN/inf/zero in price, size or stop. Size is on the volume step and ≤ the size the risk manager approved.
5. **State unchanged**: no new position on the same symbol or correlated cluster since approval, the kill switch is off, and the account is still connected and trade-enabled.
6. **Re-check the cost and spread limits** with the live spread (spreads can jump between approval and send).

## File-based emergency stop
- If a file named `STOP` exists in the app data folder (or the path set in settings), **no new entries** are sent. Open positions keep their broker-side stops.
- `STOP_ALL` additionally closes all app-managed positions.
- The file is checked every loop. The UI shows a banner while it is present.
- Purpose: a kill switch that still works when the UI is unreachable (VPS, headless mode, UI crash).

## Acceptance criteria
- [ ] Chaos tests on paper broker: random disconnects/timeouts never create duplicate or naked positions.
- [ ] Approval expiry and price-drift cancellation tested.
- [ ] Auto mode cannot be enabled before unlock conditions (test).
- [ ] Reconciliation adopts a manually opened MT5 trade within 5 s.

## Pitfalls
- Rejections due to stops level / freeze level — validate before sending.
- Netting accounts merge positions: track by symbol, not ticket.

## References
- ARCHITECTURE §2 data flow, §6 permissions.

## Status (v1 build)
Code: `core/app/execution/` — `permissions.py` (account + strategy modes, Auto unlock: 30 days paper inside the
simulated band, or the typed phrase "I understand the risks"; pause on mismatch), `orders.py` (state machine with
allowed transitions), `audit.py` (pre-send audit, every failure reported), `engine.py` (submit/approve/cancel/expire,
send with one client id and lookup-before-resend, stop attached or position closed, reconciliation, STOP/STOP_ALL
files, run loop), `management.py` (ATR/chandelier trailing, partial take-profit + breakeven, time stop; tighten-only).

- [x] Chaos test on a NON-idempotent flaky paper broker (dropped sends, lost answers, failed position lists):
      no order executed twice, none sent without its stop. Mutation check: with lookup-before-resend disabled the
      test fails ("an order was executed twice").
- [x] Approval expiry (120 s) and price-drift (> 0.25 ATR) cancellation.
- [x] Auto mode can't be enabled before the unlock conditions.
- [x] Reconciliation adopts a trade opened outside the app on the next cycle (paper broker).
      [ ] Same with a trade opened by hand in MT5 (live check with the user).
- Audit events go to an in-memory `AuditTrail` until T20's persistent log exists.
- Added 2026-12-25: freeze-level check. A stop or target is not changed while the price is closer to it than the broker allows
  (`SymbolSpec.freeze_level_points`, read from MT5 and MT4). Closing a trade is always tried: the broker decides.
