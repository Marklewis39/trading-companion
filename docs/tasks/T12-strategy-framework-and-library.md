# T12 — Strategy framework & built-in strategy library

**Phase:** 2 · **Depends on:** T11 · **Effort:** 7–10 days

## Goal
A plug-in framework where every strategy is a small, declarative, testable unit that emits `Signal`s with a
stop, targets, confidence and a plain-language rationale — plus a starter library ordered by **strength of evidence**.

## Framework specification
```python
class Strategy(Protocol):
    id: str; version: str; name: str; description: str
    evidence_grade: Literal["strong", "moderate", "experimental"]
    asset_classes: set[AssetClass]; timeframes: set[str]
    suitable_regimes: set[Regime]
    params: ParamSpace                      # name, default, allowed range (for T14 robustness tests)
    def warmup(self) -> int
    def on_bar(self, ctx: StrategyContext) -> list[Signal]   # ctx: closed bars, indicators, structure, regime, MTF, calendar
```
- Strategies are **pure**: no I/O, no clock, no randomness without a seeded RNG → deterministic backtests.
- Strategies never size positions (risk manager does) — they output stop and target prices.
- **Ensemble/scorer**: when several strategies fire on one symbol, combine into one recommendation: agreement raises
  confidence, conflict → "no trade". The probability shown is `p_win` from the T27 prediction layer (meta-label model or base rate), never hand-set.
- **Rationale builder**: each condition that fired contributes a sentence ("Price closed above the 55-day high",
  "Trend strength (ADX 31) is strong").
- Only strategies with `status=approved` from the validation lab (T14) can send signals beyond paper mode.

## Built-in library (initial)
| # | Strategy | Grade | Rules (defaults) |
|---|----------|-------|-----------------|
| S1 | **Turtle / Donchian breakout** | strong (trend following) | Long on close > 55-bar high (System 2) or 20-bar (System 1, skip if last S1 signal was a winner); stop 2N (N = ATR20); exit on 20-bar (S2) / 10-bar (S1) opposite channel; optional pyramiding every ½N up to 4 units — sizing handled by risk manager. D1. |
| S2 | **Time-series momentum** | strong | Sign of 12-month (or 3/6/12 blend) return sets direction; volatility-scaled; monthly/weekly rebalance; across FX, gold, indices, BTC. |
| S3 | **MA trend + pullback** | moderate | Bias: price > EMA200 & EMA50 > EMA200 (D1); entry H4/H1 pullback to EMA20/50 zone with bullish close; stop below swing low or 1.5×ATR; target 2R + trail by chandelier (3×ATR from highest high). |
| S4 | **Connors RSI(2) mean reversion** | moderate (indices/stocks) | Close > SMA200; RSI(2) < 10 → long at close; exit close > SMA5; protective stop 3×ATR (original has none — we add one); indices & large stocks only; regime = range/uptrend. |
| S5 | **Bollinger reversion in ranges** | experimental | Regime = range; close below lower band then back inside → long to middle band; stop 1×ATR beyond extreme. |
| S6 | **Opening-range breakout** | moderate (stocks in play) / experimental (CFDs) | First 5/15-min range after cash open; trade break with stop at the other side; end-of-day exit; costs decide viability — must pass T14 on the user's broker costs. |
| S7 | **Carry tilt (FX)** | moderate | Positive swap direction filter for trend signals; never a standalone strategy for retail sizes. |
| S8 | **SMC/ICT setup** | experimental | HTF bias (D1/H4 structure) → liquidity sweep → CHoCH on LTF → entry at FVG/OB in discount (long) within London/NY kill zone; stop beyond sweep; target opposite liquidity. Must beat random-entry baseline in T14 before approval. |
| S9 | **Price-action at S/R** | experimental | Pin bar / engulfing at a strength ≥ 3 S/R zone in the direction of the HTF trend; stop beyond wick; 2R target. |

### Strategies added from the YouTube course review (all experimental)
| # | Strategy | Rules (defaults) |
|---|----------|-----------------|
| S10 | **Pullback continuation (Graystone-style)** | D1 (or H4). Trend by structure; wait for pullback into prior S/R (or 38.2–61.8% Fib); trigger = first candle that **closes beyond the previous candle's low (short) / high (long)**; entry stop order 2 pips (≥ 0.1×ATR) beyond trigger candle; stop beyond pullback extreme + buffer; target = previous run's extreme close. |
| S11 | **Breakout-retest (flags & wedges)** | Regime "volatile trend" (closes above MA20) for flags; wedge = flat resistance + rising lows over 20–100 bars; wait for breakout close, then retest of the broken level + first candle in trade direction; stop = swing ± 1×ATR; target = next structure or 2R; move stop to breakeven at 1R. |
| S12 | **SMC 5-box mechanical plan (Trading Geek)** | M15 only; EURUSD/GBPUSD/AUDUSD; London session (NY fallback). (1) BOS defines trend and swing range; (2) pullback into premium (short) / discount (long); (3) identify liquidity above/below swings; (4) zone that **swept liquidity** (refine to pivot candle on M5); (5) limit at zone edge, stop beyond zone (min 2 pips), TP 3R, set-and-forget. Trend-only. |

### News strategies (from the news research; all experimental, event data from T08)
| # | Strategy | Rules (defaults) |
|---|----------|-----------------|
| N1 | **Post-release continuation** | Tier-1 release with \|z_surprise\| > 1. Wait 15–30 min until spread < 1.5× median. Enter in the surprise direction only after a close beyond the first 15-min post-release range. Stop = other side of that range or 1.5×ATR; time stop at session end. |
| N2 | **Post-release fade** | Spike > 2×ATR(M15) but \|z_surprise\| < 0.5. Fade back toward the pre-release price after the first 15 min. Same stops; tested against N1. |
| N3 | **Pre-FOMC drift** (US indices) | Long from prior close to 14:00 ET on FOMC day. Kept as a **control** (evidence says it disappeared after 2015). |
| N4 | **Earnings-surprise drift** (stocks) | Microcaps with a liquidity filter only; needs consensus EPS data. |
| N5 | **Headline sentiment** | LLM-tagged headlines (T08). **Forward-test only** on post-install data. Judged after ≥ 300 events. |
Spike trading at the release second is **excluded** (latency, spread, slippage, broker restrictions).

**Strategy options exposed as parameters** (so T14 can test each variant instead of trusting the videos):
`entry_mode = risk (limit at zone edge) | midpoint (50% of zone/FVG) | confirmation (wait for LTF market shift)`;
`zone_method = range | pivot`; `require_sweep: bool`; `require_premium_discount: bool`;
`exit_mode = fixed_R | structure_target | atr_multiple | ma20_trail | chandelier`; `management = set_and_forget | breakeven_at_1R | partials`.

### Trading Plan builder (from V2/V5 "mechanical plan")
A no-code screen where the user's plan has exactly four sections — **Entry criteria**, **Exit rules**, **Trade management**, **Risk management** — compiled into a `Strategy` + risk settings. Ships with templates S1–S12. Every user plan goes through T14 before it can leave paper mode.

## Steps
1. `strategies/base.py`, registry, param spaces, rationale builder, ensemble scorer.
2. Implement S1–S4 first (best evidence), then S5–S9.
3. Unit tests with synthetic bar sequences that must / must not trigger each rule.
4. A **strategy card** per strategy (markdown in `strategies/cards/`) — what it does, when it works, when it fails,
   evidence, plain-English summary — rendered in the UI.
5. User-created strategies (later): a no-code rule builder that composes indicator/structure conditions into the same interface.

## Acceptance criteria
- [x] Each strategy deterministic (same input → same signals).
- [x] Each strategy has a card, unit tests and declared regimes/timeframes.
- [x] Ensemble outputs "no trade" on conflicting high-confidence signals.
- [x] Unapproved strategies cannot emit beyond paper (test).

## Status (2026-12-15): done

- **Code:** `core/app/strategies/`
  - `base.py`: `Strategy`, `Param` (checked ranges and choices), `Signal`, `Rationale`, grade weights.
  - `context.py`: `Features` holds the causal inputs once (bars, T10 reading, T11 regime and stacks, news, swap).
    `StrategyContext` cuts every array at bar t, so a strategy cannot read the future.
  - `runner.py`: replays a strategy bar by bar with a virtual book (one trade at a time, pending orders fill or
    expire, stop checked before target). It applies the `suitable_regimes` gate through T11's `allows()`.
  - `ensemble.py`: best signal per family, weighted by grade. Each family counts once.
    Confident signals on both sides give "no trade". `p_win` stays empty until T27 calibrates it.
  - `status.py`: `StatusStore`. Only `by="validation_lab"` (T14/T15) can approve; anything else raises.
  - `rules.py`: the Trading Plan backend: four sections, condition vocabulary, `compile_plan()` and 3 templates.
  - `registry.py`: the 19 strategies, `catalog()`, and `evaluate()` (strategies that suit the timeframe, carry
    tilt applied, controls skipped, one failing strategy logged and skipped).
  - `library/`: S1-S12, N1-N3. `cards/`: one markdown card per strategy.
- **Library:** S1 Turtle (system 1/2, skip-after-winner), S2 time-series momentum (weekly review), S3 MA pullback,
  S4 Connors RSI(2) with a 3×ATR stop, S5 Bollinger reversion, S6 opening-range breakout (New York, one a day,
  flat by the close), S7 carry tilt (filter only), S8 ICT setup (`entry_mode`, `require_sweep`,
  `require_premium_discount`, kill zones), S9 candle at a 3-touch level, S10 pullback continuation (stop order),
  S11 breakout-retest (break-even at 1R), S12 five-box plan (`zone_method`, 3R), N1 post-release continuation,
  N2 post-release fade, N3 pre-FOMC drift (control).
- **Safety gate:** `ExecutionEngine.strategy_status`. An order whose `strategy_id` belongs to the library (or is
  a `user:` plan) and is not approved goes to paper whatever the account's mode. The order carries the warning
  "not approved by the validation lab yet". Manual orders are not affected.
- **API:** `GET /v1/strategies` (library, cards, status), `GET /v1/strategies/templates`,
  `POST /v1/strategies/plans:check` (422 says what is wrong), and `GET /v1/analysis/{symbol}` (chart, market
  sentence, strategy view). Plans now carry `strategies`. A warning is added when the library leans the other way.
- **Panel:** the Plan tab shows what the strategies say (lean / disagree / no setup), each setup's reasons,
  evidence grade and "paper only". The Learn tab lists the library with each card and what to expect
  (e.g. Turtle wins only 35-40% of trades).
- **Tests:** `core/tests/strategies/test_strategies.py` (54 tests).
  - Must-trigger and must-not-trigger fixtures for every rule. S8-S12 use hand-made T10 detections.
  - Determinism and replay for every strategy: signals made on data up to bar T equal the full run's.
    The replay cuts exactly where signals fire. A one-bar look-ahead planted in the context failed 9 of 14 cases;
    the rest emit nothing on random data and are covered by their own rule tests.
  - Ensemble conflict and family counting, the approval gate (engine and store), plan validation.
  - API: `tests/api/test_panel.py`.
- **Not built (on purpose):**
  - N4 earnings drift needs consensus EPS data.
  - N5 headline sentiment is forward-test only and waits for T08 tagging.
  - S1 pyramiding is left to the risk manager.
  - The Trading Plan builder screen is deferred to the T23 trading-plan step; the backend exists.
  - Volatility scaling for S2 is the risk manager's job: the signal only gives direction.
- **Added 2026-12-23:** S6b, the opening-range breakout with a gap check, a closer stop and a target of twice the risk
  (`library/intraday.py`, card `s6b_orb_gap.md`). In a first test it did not clearly beat luck. S6 itself is unchanged.
- **Added 2026-12-23:** S15, a buy-only crypto trend rule (`library/trend.py`, card `s15_crypto_trend.md`), from the study
  [Areas not covered](../studies/uncovered-areas.md). Not validated by the lab; paper only.
- **Added 2026-12-30:** S16, a weak-close bounce for stock indices (`library/reversion.py`, card `s16_weak_close.md`).
  It broke even after costs in the bot's own backtest; paper only.
- **Added 2026-12-20:** S13 multi-speed trend and S14 late-day momentum (`library/institutional.py`), from the study
  [How institutions trade](../studies/how-institutions-trade.md). Both failed validation and stay on paper.
- **Naming note:** `app.strategies.Signal` is the library's rich signal. `app.domain.Signal` stays the small
  wire type.
- **Results so far:** none claimed. Every strategy is paper only until T13 backtests it and T14 validates it on the
  user's broker costs.

## Pitfalls
- Don't stack many confirmations from correlated indicators — it overfits and looks "smarter" than it is.
- Turtle-style systems have low win rates (~30–40%) and long drawdowns; the UI must set this expectation.

## References
- Knowledge base: Strategy families; Evidence & backtesting.
