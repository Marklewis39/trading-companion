# T28 — Trade Planner & pre-trade simulation

**Phase:** 2 · **Depends on:** T01, T02, T03/T05, T07, T09, T16 (T27 and T12 improve it later) · **Effort:** 6–8 days

## Goal
The app's main screen and flow:
1. The user types **market, capital, profit wanted, time limit**, and optionally a direction.
2. The bot **fills in direction, entry, stop, target, lot size and margin** within the risk rules.
3. It **simulates the trade thousands of times**.
4. It gives an honest **Go / Caution / Warn / Blocked** verdict with reasons and improvement suggestions.
5. The user then re-simulates, paper-trades, places the trade (after confirmation) or cancels.

See ARCHITECTURE §2b.

## Why
This is the flow the user asked for. It turns every trade into a planned, sized and simulated decision. It also teaches beginners why some targets are unrealistic, before money is at risk.

## Inputs (`TradePlanRequest`)
| Field | Meaning | Validation |
|---|---|---|
| `symbol` | e.g. XAUUSD, EURUSD, BTC/USDT | Must exist on a connected account (or paper) |
| `capital` | Money the user dedicates to this trade (the base for risk %) | > 0, ≤ account equity |
| `target_profit` | Money wanted from this trade, after costs | > 0 |
| `time_limit` | How long the trade may stay open (e.g. 30 min … 30 days) | ≥ 2 bars of the execution timeframe |
| `direction` | `auto` (default) / `buy` / `sell` | Sell blocked on spot crypto |
| `max_risk` | Optional; default from T16 (0.5% of capital, hard cap 2%) | Never above the T16 hard cap |
| `mode_after` | `simulate_only` / `paper` / `live` | Live needs the permission (T23) |

## Filling in the plan (`planner/fill.py`)
1. **Context** from the market at the time of the request:
   - bid/ask, spread, symbol spec (T01);
   - ATR and volatility forecast for the time limit (T09/T27);
   - nearest S/R and swing levels (T10 when available, else Donchian/swing fallback);
   - session, news windows (T08), regime (T11).
2. **Direction**, if `auto`:
   - Use an approved strategy signal if one is active on the symbol (T12/T14).
   - Otherwise use the trend state on the higher timeframe.
   - If neither gives a clear bias, report "no edge: direction is a coin flip" and let the user choose. Never pretend.
3. **Execution timeframe** from the time limit: ≤ 2 h → M5; ≤ 1 day → M15; ≤ 5 days → H1; longer → H4.
4. **Stop**: beyond the nearest structural level against the trade, plus a buffer of max(0.25×ATR, 3×spread). If no level is within 0.5–3×ATR, use 1.5×ATR. Must pass T16's stop-distance bounds and `trade_stops_level`.
5. **Size**: `lots = floor_to_step(min(max_risk ÷ money_at_risk_per_lot(stop), margin_cap))`. If this is below `lot_min`, the plan is **Blocked** with the small-account explanation (T16).
6. **Target**: price distance that yields `target_profit + round-trip costs` at that size. Then check it:
   - **Realism**: target distance ÷ expected move over the time limit (σ√T). If > 2.0 → flag "needs an unusually large move"; if > 3.0 → "very unlikely in this time".
   - Target must sit before the next major opposing S/R level, otherwise flag "target is beyond resistance at …".
7. **Margin** from the spec / `order_calc_margin` (MT5) and a leverage check (T16 effective-leverage caps).
8. **Optimiser** (on request, or when the first fill is Warn): search over stop multiple {1.0, 1.5, 2.0, 2.5}×ATR or structure, entry type {market, limit at the pullback level}, and time limit ±50%. Maximise **expected value after costs** subject to the risk cap and P(target first) ≥ the user's minimum (default 35%). Return the best 2–3 alternatives as suggestions with their odds.

## Simulation (`planner/simulate.py`)
- **Paths:** N = 10,000 (configurable 2,000–50,000) price paths on the execution timeframe until the time limit.
  - Returns are **block-bootstrapped** from the last 1–2 years of that symbol's bars (block = 1 session) and rescaled to the current volatility forecast. This keeps fat tails and volatility clustering.
  - The drift is **zero** unless an approved strategy with a calibrated `p_win` (T27) supplies one. In that case the simulation uses the strategy's historical outcome distribution instead of a drift (no invented edge).
- **Costs:** spread on entry and exit, commission, slippage, and swap/funding if the path crosses rollover or a funding time.
- **News:** if a Tier-1 event falls inside the window, inject a jump drawn from that event's historical reaction distribution (T08 data). If that data is missing, use a 3×ATR(M15) symmetric jump.
- **Weekend:** if the window crosses the FX/metal weekend, add a gap drawn from historical weekend gaps; stops fill at the gap price.
- **Outcomes per path:** target first / stop first / neither by the time limit (closed at market). Intrabar order is unknown, so if both are touched in one bar, count it as **stop first** (conservative).
- **Outputs:**
  - P(target), P(stop), P(timeout) with 95% Monte Carlo intervals;
  - expected P&L, median and 5th/95th percentile P&L;
  - expected holding time;
  - the breakeven win rate after costs;
  - **base rate**: how similar historical setups resolved (same symbol, similar stop/target in ATR and time limit), with n and a Wilson interval (T27 base-rate method).
- **Performance:** 10,000 paths × 500 steps must finish in < 1.5 s on a laptop (numpy vectorised; numba if needed).

## Verdict (`planner/verdict.py`)
| Verdict | Rule (defaults) | Message style |
|---|---|---|
| **Blocked** | Any T16 hard rule fails (risk cap, minimum lot, daily lock, news window in Approve/Auto modes, spread, margin) | "I can't place this: …" plus what would make it allowed |
| **Warn** | Expected value after costs < 0 **and** P(target) < breakeven − 5 pts, or realism ratio > 3, or a news event inside the window | "This is more likely to lose than win because …" |
| **Caution** | EV ≈ 0 (within ±0.05R), or no validated edge, or realism ratio 2–3 | "Roughly a coin flip after costs …" |
| **Go** | Positive EV after costs from a **validated** strategy (T14), P(target) ≥ breakeven + 5 pts, no warnings | "The odds favour this plan because …" |

- Without a validated strategy, the best possible verdict is **Caution**. The app never "encourages" a coin flip.
- Every verdict lists 2–5 reasons and up to 3 **improvement suggestions** with their new odds.

## Decision step
- **Simulate again**: new inputs, or "use suggestion N".
- **Paper-trade it**: opens the plan on the paper broker with live prices (forward test). The plan, the simulated odds and the real outcome are linked in the journal.
- **Place real trade**: a confirmation dialog repeats in money terms "If the stop is hit you lose about $X (Y% of capital). Target pays about $Z. The bot's odds: …". The user confirms (in Approve mode), then the order goes to T17 with the full pre-send audit. Plans expire after 2 minutes or once price moves > 0.25×stop, and then must be re-simulated.
- **Cancel**: logged with the reason, if given.

## API (T21)
- `POST /planner/plan` → filled plan plus verdict (fast path, < 2 s).
- `POST /planner/simulate` → re-simulate with changes.
- `POST /planner/{id}/paper`, `POST /planner/{id}/execute` (needs the permission and confirmation token), `POST /planner/{id}/cancel`.
- WebSocket progress for long simulations.

## Acceptance criteria
- [ ] On a zero-drift random walk with no costs, simulated P(target first) matches the gambler's-ruin value s/(s+t) within ±1.5 pts for 10 combinations.
- [ ] Adding costs lowers P(target) and EV by the expected amount (unit test).
- [ ] The minimum-lot case returns **Blocked** with the small-account explanation, never a rounded-up size.
- [ ] A Tier-1 event inside the time limit adds the news warning and widens the P&L distribution.
- [ ] Without an approved strategy the verdict is never **Go**.
- [ ] Plan → paper trade → outcome shows in the journal next to the predicted odds.
- [ ] 10,000 × 500-step simulation in < 1.5 s on the reference laptop.
- [ ] Every number in the response has a plain-language explanation string for Learn mode (T30).

## Tests
- Property tests: size never exceeds the risk cap; target profit after costs ≈ the requested profit (±1 lot step).
- Golden-file tests for XAUUSD, EURUSD and BTC/USDT plans with fixed seeds.
- Weekend-crossing plan applies the gap model; perp plan crossing a funding time applies funding.

## Pitfalls
- The user's "capital" is not the amount at risk. Always show both, in money.
- Large profit targets with tight time limits make the optimiser want bigger size. The risk cap must always win.
- Bootstrap windows that include a crash dominate the tails. Show "includes March 2020-type days" when they do.
- Don't recompute the plan silently while the user is reading it. Show "prices moved — re-simulate".

## References
- Knowledge base: Monte Carlo section, Size from the stop, Risk-management videos (R, breakeven win rate), Prediction (base rates), News.
- T15 (account-level goal planner) reuses `planner/montecarlo.py`.

## Status (v1 build)
Code: `core/app/planner/` — `fill.py` (timeframe, direction, structural/ATR stop, size, target from the profit
wanted, realism ratio, opposing level), `montecarlo.py` (block bootstrap of whole OHLC bars, de-meaned and
rescaled to EWMA volatility; stop-first ties; gap fills; jumps and carry; memory-bounded chunks; historical base
rate with Wilson interval), `planner.py` (risk-manager check, verdict, optimiser, plain-language explanations,
staleness, confirmation text, `send`), `journal.py` (plan ↔ order ↔ outcome).

- [x] Gambler's ruin: 10 combinations within ±1.5 points (zero drift, no costs).
- [x] Costs lower P(target) and EV by the expected amount.
- [x] Minimum-lot case → Blocked with the small-account explanation; never rounded up.
- [x] Tier-1 event in the window → news warning, Warn verdict, more trades resolved early.
- [x] Never Go without a validated strategy.
- [x] Plan → paper trade → outcome in the journal next to the predicted odds.
- [x] 10,000 × 500 steps < 1.5 s (≈0.5 s here).
- [x] Every number has a plain-language explanation (`TradePlan.explain`).
- Weekend crossing applies the gap model; perpetual crossing a funding time pays funding.
- Left out on purpose (2026-12-25): limit-entry alternatives in the optimiser. The simulation assumes no drift, so waiting for a better
  price would look better than it is: it ignores that good trades often run away without filling the order.
- Not yet: strategy outcome distributions (T27); real news reactions
  (T08 part B); API endpoints and WebSocket progress (T21); the screen (T29).
- Found while testing: pandas date ranges can come back in microseconds; the planner converts them to nanoseconds.
