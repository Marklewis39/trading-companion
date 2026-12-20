# T15 — Monte Carlo goal planner

**Phase:** 3 · **Depends on:** T13, T16 · **Effort:** 5–6 days

## Goal
The user enters **capital, profit target, time horizon, maximum acceptable loss and an objective**; the app
runs thousands of simulations of the chosen strategy (or a specific trade) and answers in plain language:
how likely the goal is, what the realistic range of outcomes is, and what position size best serves the objective
**without breaching the loss limit**.

## Inputs (`UserGoal`)
capital · target return (e.g. +20%) · horizon (days) · max loss (e.g. −10%) · objective
(`max_profit` | `best_balance` | `hit_target` | `safest`) · strategy/strategies · markets.

## Simulation method
1. **Trade-return source**: the strategy's **out-of-sample** trade results in R-multiples from T14 (never in-sample).
   Haircut expectancy by the edge-decay factor (default ×0.5 for textbook strategies).
2. **Resampling**: stationary block bootstrap (Politis & Romano; mean block length ≈ 5–10 trades) to keep streaks/clustering.
3. **Trade count over the horizon**: Poisson with the strategy's historical trades/day.
4. **Stress overlays** (shown side by side): win rate −5 pts, costs ×2, one gap loss of 3R.
5. **Paths**: 5,000 default (10,000 for "precise"), vectorised numpy; seeded; < 1 s.
6. Path stops when target hit, max-loss hit (account-level stop), or horizon ends.
7. **Single trade mode**: for one recommended trade, P(TP before SL) from historical analogues + barrier approximation;
   shown with sample size.

## Sizing optimiser (risk per trade r ∈ 0.1% … 2%, step 0.05%)
| Objective | Choose r that… | Hard constraints (all objectives) |
|-----------|----------------|-----------------------------------|
| `max_profit` | maximises median ending equity | P(hit max-loss) ≤ 5%; r ≤ 0.5 × Kelly; r ≤ user cap (≤ 2%) |
| `best_balance` (default) | maximises median return ÷ 95th-pct drawdown | same |
| `hit_target` | maximises P(target before max-loss) | same **and** only if OOS expectancy > 0 with ≥ 100 trades |
| `safest` | minimises P(loss > 5%) while median return > 0 | same |

**Critical rule (from the knowledge base):** for a losing system, increasing risk *raises* the chance of hitting a
target (gambling). `hit_target` must therefore never increase risk unless the edge is proven positive out of sample;
otherwise the planner says "No size makes this goal sensible with this strategy".

Kelly reference: `f* = p − (1−p)/b` (b = avg win/avg loss in R). Display only as an upper bound; default cap ½ Kelly,
and ¼ Kelly when sample < 200 trades.

## Output (plain language + charts)
- Probability of reaching the target · probability of hitting the loss limit · median outcome ·
  10th/90th percentile range · worst 5% outcome · expected max drawdown (median & 95th pct) · expected trades.
- **Feasibility rating**: Realistic / Ambitious / Aggressive / Unrealistic, based on required return vs the strategy's
  historical return distribution over the same horizon (e.g. target above the 90th percentile = Aggressive; above 99th = Unrealistic).
- **Fan chart** of equity paths (5/25/50/75/95 percentiles), histogram of ending equity.
- **Suggestions**: "Lower the target to +8% (54% chance)" / "Extend horizon to 3 months" / "Use 0.6% risk per trade".
- Always: "Simulations are estimates based on past behaviour, not guarantees."
- **Daily/monthly target sanity check** (video 8): targets above ~1%/day or ~10%/month show P(reach target) next to P(≥50% drawdown) at the risk the target would need. Example card: "To make $5–10 a day on $100 you'd need about 10% risk per trade. With a 45%-win, 2R strategy that gives a 94% chance of losing half the account within 200 trades."
- **Ruin demo** (educational): the same strategy at 1%, 2%, 5% and 10% risk, as side-by-side fan charts.

## Steps
1. `planner/montecarlo.py` (bootstrap, paths), `planner/optimizer.py`, `planner/feasibility.py`, `planner/explain.py`.
2. Validate against closed-form gambler's-ruin probabilities for i.i.d. fixed-R trades (e.g. win rate 40%, 2:1 payoff,
   +20%/−10% barriers: P(target first) ≈ 98% at 0.5% risk, 85% at 1%, 65% at 2%) within ±2 pts.
3. API endpoints for planner runs; cache by (strategy approval id, inputs).

## Status (2026-12-16): done

- **Code:** `core/app/planner/goal/`
  - `models.py`: `UserGoal` (capital, target, horizon in days, loss limit, objective, strategies, risk cap ≤ 2%,
    the user's current risk, paths: 5,000 default, 10,000 with `precise`).
  - `montecarlo.py`: `TradeSource` takes the strategies' latest validation records from the lab registry:
    out-of-sample trades in R (never in-sample), trades per day (out-of-sample trades ÷ out-of-sample years), the
    edge-decay haircut and the cost of doubled costs per trade (from the lab's stress run). A positive
    expectancy is cut by the haircut by shifting every trade down, so streaks and fat tails stay. Several
    strategies are pooled (rates add up). The numba kernel draws the trade count per path from a Poisson
    distribution and resamples with the stationary block bootstrap (mean block 7 trades). It risks a fixed
    share of current equity per trade (or of the starting capital, for the textbook check). A path stops at the
    target or the account loss limit. All risk levels share the same random trades. It records the
    highest equity reached before the loss limit, so the chance of any other target comes from the same run.
  - `optimizer.py`: grid 0.10%–2.00% (step 0.05%, never above the user's cap). Hard limits: P(loss limit)
    ≤ 5%, risk ≤ ½ Kelly (¼ Kelly under 200 trades). The four objectives are as specified; ties go to the
    smaller risk.
  - `feasibility.py`: Realistic / Ambitious / Aggressive / Unrealistic, from where the target sits in the
    strategy's own outcome distribution over the horizon at the chosen risk (median, 90th, 99th percentile).
    The daily/monthly sanity card applies above ~1%/day or ~10%/month: the risk the target would need for
    even odds, next to the chance of a 50% drawdown within 200 trades. The ruin demo shows 1%, 2%, 5% and 10%
    risk over 200 trades.
  - `explain.py`: `plan_goal()` puts it together. It returns headline numbers, each with one sentence; the
    stress overlays (win rate −5 points, costs ×2, one 3R gap); the fan chart (5/25/50/75/95 percentiles,
    21 points) and the ending-balance histogram. It also gives suggestions (a lower target with ≥ 50%
    odds, a longer horizon ×2/×3/×6, the chosen risk), the Kelly line, warnings (not approved, haircut, small
    sample, capped paths) and the disclaimer.
- **Gambling rule:** no objective sizes up a strategy whose out-of-sample expectancy after costs and the haircut
  is not positive ("No size makes this goal sensible with this strategy"). `hit_target` also needs 100+
  out-of-sample trades. The other objectives also need a positive median outcome over the horizon. A
  strategy that trades rarely can have an edge and still lose in most short futures; the planner then says
  so and suggests a longer horizon.
- **API:** `POST /v1/goals` (capital, target, horizon_days, max_loss, objective, strategies, risk_cap, precise).
  It uses the latest validation record per strategy and the user's current risk setting. Results are cached
  by (validation records, inputs), up to 32 entries. A strategy that has not been validated, or has no
  out-of-sample trades, gets a 422 with the reason.
- **Panel:** Learn tab → "Plan a goal" (strategy from the validated ones, capital, profit wanted, days, loss
  limit, objective). It shows the feasibility line, the sizing reason, warnings, each number with its
  sentence, the fan chart, the histogram, stress lines, ideas, the sanity card, the ruin demo, the Kelly line
  and the disclaimer.
- **Single-trade mode** (spec step 7) is the T28 Trade Planner: P(target before stop) for one trade, from
  10,000 price paths, with the historical base rate and its sample size.
- **Tests:** `tests/planner/test_goal.py` (13):
  - closed-form gambler's ruin (40%, 2:1, +20%/−10%): exact lattice values 98.0% / 86.0% / 65.6% at 0.5% /
    1% / 2%, which match the spec; the simulation is within 2 points;
  - compounding against an independent simulation;
  - block bootstrap keeps losing streaks; Poisson counts and stops; haircut and stress overlays;
  - the gambling rule (higher risk does raise P(target) for the losing system, and every objective refuses);
  - objectives and hard limits; the positive-median rule;
  - feasibility, sanity card, ruin demo (10% risk, 45% wins, 2R: > 90% chance of a 50% drawdown in 200 trades);
  - every number explained in one sentence; validation records as the source;
  - speed.
  - Also a panel API test (validate, then plan a goal, cached, errors) and a panel vitest.
- **Speed:** 5,000 paths × 200 trades × all 39 risk levels: 0.2 s. A full `plan_goal` takes about 0.5–0.9 s.
- **Real check (2026-12-16):** the Turtle validation record (XAUUSD, EURUSD, USDJPY, US30; D1) has 225
  out-of-sample trades, about 20 a year, 23% winners and an average win 3.6× the average loss. Expectancy is
  +0.14 R, +0.07 R after the haircut. For +20% in a year with a −10% limit, the planner refused to size: the
  median year is a loss at every size. At 0.5% for reference: 8% chance of the target, 1% of the loss limit,
  rated Aggressive.

## Acceptance criteria
- [x] Closed-form validation tests pass.
- [x] `hit_target` refuses to scale up risk for a negative-expectancy strategy (test).
- [x] Every output number has a one-sentence explanation in the UI.
- [x] Runs in < 1 s for 5,000 paths × 200 trades.

## Pitfalls
- In-sample trades make everything look rosy — only OOS trades allowed.
- i.i.d. resampling hides losing streaks — use block bootstrap.

## References
- Knowledge base: Risk, simulation & psychology (Kelly, risk of ruin, Monte Carlo, barrier probabilities).
