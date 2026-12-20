# T19 — Copier engine

**Phase:** 7 · **Depends on:** T17, T18 · **Effort:** 5–6 days

## Goal
Mirror a selected trader's trades into the user's account with correct sizing, symbol mapping and the user's
own risk limits — and stop automatically when the trader's behaviour turns dangerous.

## Specifications
**Signal intake:** source trader's account read via investor password (polling positions every 1 s) or an official
platform API. Each new/modified/closed position becomes a `CopyEvent`.

**Symbol mapping:** canonical names from T07 (`XAUUSD.m` → `XAUUSD` → `GOLD#`); contract-size conversion
(e.g. source 100 oz/lot vs destination 1 oz/lot for some crypto-style gold).

**Sizing modes** (round **down** to lot step; skip if below min lot):
| Mode | Formula |
|------|---------|
| Equity ratio (default) | `lots_dst = lots_src × (equity_dst_allocated / equity_src) × multiplier` |
| Fixed lots | `lots_dst = fixed` |
| Risk-based | if source SL exists: size so loss at source SL = r × allocated equity; else fall back to equity ratio with a synthetic stop at 2×ATR |

**Copier limits (in addition to the T16 risk manager):**
- Allocation cap per trader (e.g. 20% of equity) and total copy allocation cap.
- Copy-specific max drawdown → auto-stop copying that trader (e.g. 15% of allocation).
- **Price deviation guard**: skip if current price is > X points (default 0.3×ATR) worse than the trader's entry.
- **Latency guard**: skip entries older than N seconds (default 30 s).
- Don't copy trades opened before the copy started (option).
- Mirror partial closes proportionally; mirror SL/TP modifications; if source has no SL, apply the user's synthetic stop.
- **Live detector watch**: rerun T18 detectors daily on the trader's new trades; martingale/grid score > 0.7 → pause and notify.

## Steps
1. `copy/intake.py` (source adapters), `copy/mapper.py`, `copy/sizing.py`, `copy/engine.py` (event → `OrderIntent` → risk → execution).
2. Copy relationship model: trader id, source, mode, multiplier, limits, status, start date, P&L attribution.
3. UI: copy setup wizard, per-trader dashboard comparing source vs copy results (slippage, skipped trades and why).

## Acceptance criteria
- [x] Replay of a recorded trader history produces copy fills with the expected size, skips and slippage.
- [x] Partial close 30% at source → 30% at destination (rounded down).
- [x] Trader switching to a grid triggers auto-pause.
- [x] Copier can never bypass the risk manager (test).

## Status (2026-12-20): done, for the paper account only
- **Package** `core/app/copytrade/`: `intake.py` (reads the account open in MetaTrader 5 every second), `sizing.py` (three
  sizing modes, partial closes), `copier.py` (engine, limits, danger watch, results). Copies are saved in `copying/` of the
  data folder and continue after a restart. The trader's account number is not saved or shown.
- **Paper only, by design.** Orders use `force_paper=True`, also in Auto mode. Real copying needs a second MetaTrader
  terminal: one terminal holds one login, so while it shows the trader's account it cannot trade the user's own.
- **Who may be copied:** the trader is checked again at the start (T18). Avoid is refused; Watch needs a confirmation.
- **Sizes** compare money per price step on both sides, which covers contract sizes and cent accounts. A size above the
  user's risk limit is made smaller, and the event log says so.
- **Limits:** 20% of the account per trader and 40% together, multiplier 2 at most, 30 s and 0.3 x ATR(14, H1) for late
  entries. Copying stops and closes everything after a fall of 15% of the money set aside, measured from its best point.
- **Reading problems:** a failed read or another login changes nothing. A missing position counts as closed only when the
  broker's history confirms it, or after 10 reads without it.
- **Danger watch:** daily, and within five minutes when several trades in one direction are open. It looks at the last 30
  days: martingale, grid, adding to losers, hidden losses, leverage. A clear sign pauses copying and raises an alert.
- **Stops** only move closer; when the trader moves one further away, ours stays. Additions to a trade are not copied, and
  a removed target stays in place.
- **API:** `GET` and `POST /v1/copy/copies`, `POST /v1/copy/copies/{id}:pause`, `:resume`, `:stop`, `DELETE`. **Screen:** Copy
  trading, with our result next to the result at the trader's own prices, and every skipped trade with its reason.
- **Checked on the real MT5 demo (read-only):** one look takes 5.5 ms (median of 20). Copying a trader who really trades
  has not been tried yet: the market was closed and the account had no open trades.
- **Not built:** copying into a real account, platform APIs as a source (eToro), more than one live trader at a time.

## Pitfalls
- Source traders with tiny accounts and huge leverage produce absurd ratio sizes — cap multiplier and always risk-check.
- Fast scalpers can't be copied profitably with polling latency; warn when source avg holding time < 5 min.

## References
- Knowledge base: Copy trading (copy mechanics).
