# T20 — Journal, audit log & notifications

**Phase:** 4 · **Depends on:** T01 · **Effort:** 3–4 days

## Goal
A complete, trustworthy record of everything: every signal (taken or not), every order, every fill, every
setting change and every risk rejection — with the reasons — plus timely notifications on the user's devices.

## Specifications
- **Storage**: SQLite (`state.db`) with migrations (`alembic` or hand-rolled). Tables: `accounts`, `permissions`,
  `strategies`, `approvals`, `signals`, `orders`, `deals`, `positions_snapshot`, `journal_entries`, `audit_events`,
  `planner_runs`, `copy_relations`.
- **Audit events** are append-only, hash-chained (`hash = sha256(prev_hash + event_json)`) so tampering is detectable.
  Event types: `SETTING_CHANGED`, `PERMISSION_CHANGED`, `SIGNAL_CREATED`, `RISK_REJECTED`, `ORDER_SENT`, `FILL`,
  `KILL_SWITCH`, `MODE_CHANGED`, `STRATEGY_STATUS_CHANGED`, `CONNECTOR_ERROR`.
- **Trade journal** per closed trade: strategy, setup screenshot data (bars + overlays snapshot), rationale, planned vs actual
  entry/stop/target, R-multiple, MAE/MFE, costs breakdown, holding time, regime at entry, user notes & emotion tag (optional).
- **Analytics**: performance by strategy / symbol / session / weekday / regime; plain-language weekly review
  ("Your best results come from gold trend trades in the London session; your manual trades after losses performed worst").
- **Notifications** via `apprise`: desktop toast (default), Telegram, email, Pushover/ntfy. Types: signal, approval request,
  fill, stop hit, limit lock, connector down, kill switch. Quiet hours. Approvals can't be done from email (security);
  Telegram approve buttons only with a paired chat and a PIN.
- Export: CSV/Excel of trades; JSON of audit log.

## Journal tags (from the YouTube course review, V2 backtest spreadsheet)
Each trade also stores: market condition, phase (run/pullback), S/R touch count, angular S/R Y/N, Fib level reached, deceleration Y/N, trigger type, zone type (OB/FVG/flip/S&D), swept liquidity Y/N, premium/discount, session, rule breaks. The analytics view can slice results by any tag. A filter that looks good here is flagged as a **hypothesis** and has to pass T14 before it changes a live strategy (data-snooping control).

**R-multiple analytics (video 9):** store `planned_risk_ccy`, `planned_R` (target ÷ risk) and `realised_R` (P&L ÷ planned risk) on every trade. The analytics view shows:
- the R distribution, average win R, average loss R and expectancy in R;
- the number of trades worse than −1.1R (stop discipline / slippage);
- "green but bad" trades: realised R < 0.5 while planned R ≥ 2.

Weekly review highlights them in plain language ("3 trades lost more than planned — check stops").

## Additions from the Jarvis code review
*(From the review of the Jarvis bot files, 2026-12-09.)*
- **Rejected ideas are first-class records.** Every skipped signal is stored with all its reject reasons (T16), the news check result and the pre-send audit result, so it appears in the journal next to the trades that were taken.
- **"Why I said no" summary** in the daily and weekly reports: the top 3–5 reject reasons with counts ("spread too wide vs stop ×7, news window ×4"). Also: "missed winners", i.e. skipped ideas that would have hit their target, computed by replaying the signal. This shows when a rule costs more than it saves. **Rule changes still go through T14.**
- **Instrument/strategy "on the bench" view.** When T14 live monitoring pauses a strategy on a symbol (drawdown beyond the simulated 95th percentile, or live expectancy below the simulated 5th percentile), the journal shows it as *benched* with the reason and the date it can be reviewed. Jarvis benches after 6 losing trades; we use the simulation-based trigger instead, because 6 trades is mostly luck.
- **Optional assistant voice** (Settings → Notifications), off by default: daily and weekly reports and important alerts phrased as a conversational assistant. Delivered as text, optional text-to-speech, and Telegram. Purely presentation; the wording never adds or hides information.

## Acceptance criteria
- [ ] Every order in tests has a matching chain of audit events from signal to close.
- [ ] Hash chain verification detects a modified row.
- [ ] Weekly review generated from fixture data.
- [ ] Secrets never appear in logs or audit events (scanner test).

## References
- Knowledge base: Psychology (journaling, behavioural guardrails).

## Status (v1 build)
Code: `core/app/journal/`
- `audit.py`: `AuditLog` (SQLite `audit_events`, append-only, `hash = sha256(prev_hash + event_json)`, `verify()`
  returns the first broken row). Secrets are redacted before writing: credential-like keys (password, token, api key,
  PIN, auth, cookie…) and any value registered with `add_secret`. It is callable, so it plugs straight into the
  execution engine's `audit` hook; engine event names map to the spec's event types (`ENGINE_EVENTS`). JSON export.
- `trades.py`: `TradeRecord` (plan vs actual, planned risk, planned R, realised R, costs, MAE/MFE, session, regime,
  tags, note, emotion), `SignalRecord` (every idea, taken or not, with all reasons), `trade_from_deals` (built from the
  platform's deals), `TradeJournal` (SQLite `journal_entries` + `signals`, annotate, CSV export).
- `analytics.py`: stats by strategy / symbol / session / weekday / regime / any tag, R distribution, stop discipline
  (< −1.1R), "green but bad", top reject reasons ("why I said no"), missed winners, plain-language `weekly_review`
  (no patterns claimed from fewer than 5 trades; under 20 trades it says results are mostly luck).
- `notify.py`: `Notifier` (quiet hours with time zone, urgent kinds always sent, held messages flushed as one
  summary, a broken channel never stops the others), `apprise_sender` (optional extra `notify`),
  `RemoteApprovals` (never by email; Telegram only from the paired chat with a ≥ 6-digit PIN stored as a salted
  PBKDF2 hash; locks after 3 wrong PINs).
- The execution engine records every idea and every closed trade in the journal when one is attached.

- [x] Every order has an audit chain from signal to close, found by its client order id; the chain verifies.
- [x] Hash-chain verification detects a modified row and a deleted row.
- [x] Weekly review generated from fixture data.
- [x] Secrets scanner test: stored database bytes, JSON export and log output contain no secret.
- Added 2026-12-24: skipped ideas are replayed hourly on 15-minute prices (`replay.py`), and the review says how many would have reached
  the target and how many the stop. The Journal screen saves all trades as a CSV file that opens in Excel.
- Added 2026-12-24: "Replay on the chart" opens the chart at the time of the trade, with entry and exit marked and no live price. Before,
  it drew an old trade's levels on today's candles. This replaces the stored setup screenshot: candles are read again from the broker,
  so a trade older than the broker's history cannot be shown.
- Not yet: live apprise channels (needs the user's own Telegram/ntfy setup),
  "benched" view (needs T14), assistant voice, migrations for the
  remaining spec tables (added as each owning task lands).
