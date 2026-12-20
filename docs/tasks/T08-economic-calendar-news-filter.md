# T08 — Economic calendar, news intelligence & event risk

**Phase:** 1 (calendar + protection) · 3 (headlines + shock detector) · **Depends on:** T07 · **Effort:** 7–9 days

## Goal
Know what is happening in the world and how it affects each market:
- **Protect** the user around news by blocking, pausing, and reducing risk.
- **Explain** moves in plain language.
- **Supply event features** so news strategies (N1–N5 in T12) can be tested honestly.

Knowledge base: "News moves prices in minutes…"; notes in `research_notes/Trading bot knowledge base/news_and_events.md`.

## Why
Surprises in scheduled data are priced within minutes, retail execution around releases is poor, and unscheduled shocks break strategies built for calm markets. The evidence says the biggest win is **standing aside at the right time**. Slower news strategies are possible but must be validated.

## Steps

### Part A — Economic calendar (phase 1)
1. **`CalendarSource` interface** with adapters:
   - **`mt5_calendar`** (default for MT5 users): an MQL5 script/EA calls `CalendarValueHistory` and writes CSV/JSON to a watched folder, live and as a one-off history export. Divide values by 1,000,000; treat `LONG_MIN` as missing; convert trade-server time to UTC using T07's offset detector. Forecast history exists only from **May 2017**. The tester can't read the calendar, so backtests use the export.
   - **`finnhub` / `tradingeconomics` / `fmp`**: the user supplies a key.
   - **`csv_import`**.
   - Do **not** scrape Forex Factory (no API; terms restrict reuse).
2. **Event model**: `time_utc, country, currency, event_id, title, impact (low/med/high), tier (1/2/3), actual, forecast, previous, revised_previous, unit, source`.
3. **Surprise**: `surprise = actual − forecast`; `z_surprise = surprise ÷ sd(surprises for this event_id over a rolling 5 years)`. Sign is normalised so positive means "currency-positive" via a per-indicator table (e.g. higher unemployment = negative). Stored with the event once the actual is published.
4. **Currency → instrument mapping** (configurable table):
   - USD events affect all USD pairs, XAUUSD, US indices and BTC (risk sentiment).
   - EUR events affect EUR pairs and GER40; GBP events affect GBP pairs and UK100; and so on.
5. **Default no-trade windows** (practitioner convention, user-adjustable):
   - **Tier 1** (FOMC decision and press conference, NFP, US CPI, ECB/BoE/BoJ decisions): block new entries **30 min before → 30 min after**. For FOMC, until 60 min after the press conference starts.
   - **Other high-impact events:** 15 min before → 15 min after.
   - **Option:** close or reduce intraday positions 5 min before Tier-1 events.
6. **Spread backstop**: even without calendar data, block entries when spread > 3× its rolling median (from T07).
7. **Weekend/holiday gap warning** for positions held over the weekend (FX/metals/indices).

### Part B — Event-sensitivity of strategies (phase 2, with T14)
8. T14 reports each strategy's results **inside vs outside ±2 h of Tier-1 events** and on **shock days**. If the in-event expectancy is significantly worse (or negative while overall is positive), the strategy is flagged `event_sensitive`, and T08 blocks it for the window around the event (default ±2 h, configurable).

### Part C — Headlines and shocks (phase 3)
9. **`NewsSource` adapters** (each optional, using the user's own keys):
   - central-bank RSS: Fed press releases, monetary policy and speeches; ECB, BoE, BoJ, RBA, SNB, BoC;
   - Alpaca News (Benzinga, history from 2015, WebSocket);
   - Massive news;
   - CryptoPanic (free token, 5 req/s);
   - GDELT 2.0 (15-min global events);
   - Caldara–Iacoviello GPR index (daily).
10. **Headline tagger** (`news/tagger.py`): a small LLM (Claude Haiku via the user's key, or a local model) returns strict JSON:
    `{assets[], category: central_bank|macro_data|geopolitics|crypto_hack|crypto_regulation|etf|company|other, importance 1–5, direction_hint per asset: up|down|unclear, novelty: new|update|repeat, one_line_explanation}`.
    - De-duplicate by fuzzy title match; cache by URL hash; batch requests; daily cost cap with a fallback to keyword rules.
    - **Only the headline, source and watched-asset list are sent. No account data.**
11. **Shock detector** (`news/shock.py`): on each closed M1 bar, flag a shock when |return| ÷ EWMA σ > 4 **and** (spread > 3× median **or** tick count > 3× median). Shocks propagate to correlated assets via the mapping table. When a headline arrives within ±10 min, link the two.
12. **Breaking-news protection**: on a shock or a headline with importance ≥ 4 affecting a watched asset:
    - block new entries for 15–30 min (configurable);
    - optionally cut open intraday risk by 50%;
    - re-validate stops vs the current spread;
    - notify the user ("Unusual move in gold +1.2% in 2 min — likely: '…headline…'").
13. **Event features for strategies and T27**: `minutes_to_next_tier1`, `minutes_since_last_tier1`, `last_z_surprise` (per currency), `shock_active`, `headline_count_1h` by importance, `gpr_level` / `gpr_change`, `news_sentiment_1h` (N5 forward-test only).
14. **N5 forward-test logger**: from install date, store each tagged headline with the price at tag time and returns at +15 m, +1 h and +1 d per asset. T14 evaluates N5 only on this post-install data (no LLM look-ahead).

### Part D — UI hooks (with T22)
15. **"Why is it moving?" panel** per symbol: the last event with its surprise in words ("US CPI 3.4% vs 3.2% expected — hotter than forecast, usually dollar-positive, gold-negative"), linked headlines, and the shock flag.
16. **Upcoming-events strip**: the next 7 days per watched symbol, showing the no-trade windows that will apply.
17. **Skip reasons** in the Ideas feed: "Skipped: US CPI in 20 min", "Paused: breakout strategy is event-sensitive", "Paused 20 min after unusual move".

### Part E — Fail-closed option (from the Jarvis code review)
18. Setting `require_calendar_for_fx_metals`, **on by default in Approve and Auto modes**: if the calendar is unavailable or more than 24 h stale, no new FX/metals/index entries are allowed. Crypto falls back to the spread backstop and shock detector. In Suggest mode, the ideas still appear with a warning: "News calendar unavailable — check for events yourself."

## Specifications
- `is_blocked(symbol, strategy_id, t) -> (bool, reason)` combines: calendar windows, the event_sensitive flag, shock/breaking-news cooldown and the spread backstop.
- All event timestamps are UTC. The source time zone is recorded.
- The LLM never creates orders. Its output is context and features only.

## Acceptance criteria
- [ ] Given a CPI event at 13:30 UTC, an XAUUSD entry signal at 13:10 is rejected with reason "US CPI in 20 min".
- [ ] The spread backstop works with no calendar configured.
- [ ] The UI shows the next 7 days of relevant events per watched symbol.
- [ ] The MT5 calendar export round-trips: values scaled correctly, LONG_MIN → null, server time → UTC across a DST change.
- [ ] `z_surprise` sign convention is unit-tested for NFP, unemployment rate, CPI and a rate decision.
- [ ] Shock detector: on a replay of a known NFP day it fires within 1 bar of the release. On 30 calm days it fires < 1 false alarm per symbol per day.
- [ ] Tagger returns schema-valid JSON on a 200-headline fixture. With the LLM unavailable, keyword fallback tags ≥ 80% of the fixture's central-bank and macro headlines correctly.
- [ ] Network/API outage fails **safe**: an unknown calendar triggers the spread backstop and a UI warning; no LLM means keyword tagging.

## Tests
- Fixture calendars with DST transitions; duplicate and revised events; a release delayed or cancelled.
- Headline de-duplication (same story from 3 sources → 1 item, importance = max).
- Privacy test: the outgoing LLM payload contains no account id, balance or position data.

## Pitfalls
- Event times shift with DST; store UTC from the source.
- Consensus differs between vendors, so never mix sources for one event history.
- Revisions to the previous value can matter as much as the new number. Keep `revised_previous`.
- Headline floods during crises: throttle notifications (max 1 per asset per 10 min) and keep the cost cap.
- LLM "direction hints" are not predictions. The UI labels them "typical reaction", never "the bot predicts".

## References
- Andersen, Bollerslev, Diebold & Vega 2003, *AER* (FX reaction to macro surprises).
- Kurov, Sancetta, Strasser & Wolfe 2017 (pre-release drift).
- Kurov, Wolfe & Gilbert 2021 (pre-FOMC drift disappeared).
- Martineau 2022 (PEAD).
- Lopez-Lira & Tang (LLM headlines).
- BIS WP 1380 (geopolitical risk and gold).
- MQL5 calendar docs (`CalendarValueHistory`, `MqlCalendarValue`).

## Status (v1 build)
Part A code: `core/app/news/` — `events.py` (model, tiers, sign-normalised z-surprise, surprise in words),
`sources.py` (MT5 export reader, CSV, Finnhub), `calendar.py` (SQLite store, refresh, upcoming events),
`mapping.py` (currency → instruments), `risk.py` (`EventRiskFilter.is_blocked`, spread backstop,
fail-closed, weekend warning, pre-event flatten). MQL5 exporter: `bridges/mt5/MQL5/Scripts/TC_CalendarExport.mq5`
(compiles with 0 errors/warnings).

- [x] CPI 13:30 UTC → XAUUSD entry at 13:10 rejected with "US CPI in 20 min".
- [x] Spread backstop works with no calendar.
- [x] UI events strip: Markets screen, "Next 7 days", each event with its no-trade window (`/v1/markets/{symbol}/events`).
- [x] MT5 export round trip on fixtures (scaling, LONG_MIN, server time → UTC across DST).
      [x] Same on the real MetaQuotes-Demo export. Found: MT5 writes UTF-16, and shifts ALL calendar times by the server offset at request time (not the dated offset), handled. Full 2017+ history download is slow on that server; see bridges/mt5/README.md.
- [x] z_surprise sign convention: NFP, unemployment, CPI, rate decision, jobless claims.

### Parts B–E (December 2026)
Code: `core/app/news/headlines.py` (central-bank RSS, GDELT, Alpaca, Massive, CryptoPanic, GPR index CSV,
dedupe), `tagger.py` (Claude Haiku 5.5 with a strict JSON schema, URL-hash cache, batches of 20, daily cost cap,
keyword fallback), `shock.py` (1-minute shock detector, quote → M1 builder), `monitor.py` (polling, breaking-news
and shock pauses, alert throttle, stop warnings, N5 log, event features), `core/app/api/newsfeed.py` (wiring).
Endpoints: `GET /v1/news`, `GET|PUT /v1/news/settings`, `GET /v1/news/features/{symbol}`,
`GET /v1/markets/{symbol}/events`. UI: Markets (headlines, shock flag, 7-day strip), Ideas ("paused for news"
group, calendar warning), Settings → News sources (toggles, write-only keys, AI budget, pause length), news toasts.

- **Part E / wiring:** the event-risk filter was never connected to the risk manager before this. It now is
  (`RiskManager.news`), in the live launcher and the demo server. Approve/Auto: no fresh calendar → no new
  forex, metal or index trades. Suggest/Paper: ideas still show, with "News calendar unavailable — check for
  events yourself." The calendar refreshes every 30 minutes (was: once at start-up).
- **Part B:** strategies the validation lab flags `event_sensitive` are paused ±2 h (setting) around Tier-1
  events; the flags are re-read from the lab every 30 s. Skip reasons appear on ideas ("Skipped: US CPI m/m in
  20 min", "Paused: strategy 'x' does badly around big news (…)", "Paused 20 min after an unusual move in …").
- **Part C:** breaking news (importance ≥ 4, < 1 h old, about a watched market) and shocks pause the market and
  its relatives (gold/silver, US indices, BTC/ETH, oils) for 15–30 min; alerts at most 1 per market per 10 min;
  open stops within 2 spreads of the price get a warning; halving intraday trades is an option, off by default.
- **Privacy:** only headline text, source name and the watched-market list go to Claude (test enforces it).
  Direction hints are labelled "typical reaction", never "prediction".

Shock detector, as built after replaying real MT5 history (HFM gold and EURUSD):
- rule from the spec: move > 4× EWMA volatility AND (spread > 3× median OR ticks > 3× median);
- added: a move > 10× normal is a shock on its own (on this broker's gold feed the Dec 2026 payrolls jump,
  +1.4% in a minute, came with no spread or tick spike);
- added: the daily rollover (16:55–17:15 New York) is ignored (spreads 5–12× every day there);
- added: "median" is the busier of the last day and the last hour, so session opens are not news.

Acceptance:
- [x] CPI window rejection (part A), spread backstop with no calendar.
- [x] Shock detector on real data (`tests/news/test_shock_live.py`, run with `--run-mt5`): fires on the release
      bar of the Nov and Dec 2026 payrolls for XAUUSD and EURUSD; on 30 calm weekdays 13 alarms for XAUUSD
      (0.43/day) and 5 for EURUSD (0.17/day). The extra rules above were tuned on this same data, so these
      numbers are in-sample; recheck on later months.
- [x] Tagger: schema-checked JSON path tested with a fake Claude on the 200-headline fixture (batches, cache,
      cost, unknown assets dropped, bad answers fall back). **Not yet run against the real API** (needs the
      user's key in the vault).
- [x] Keyword fallback: 99/100 on central-bank + macro headlines, 189/200 overall. The fixture was written for
      this task and the rules were tuned on it: in-sample. Expect lower on real feeds.
- [x] Dedupe: the same story from 3 outlets → 1 item listing all three.
- [x] Fail-safe: no calendar → spread backstop + warning (Suggest) or block (Approve/Auto); a failing feed never
      stops the others; no key or budget used up → keyword rules.
- [ ] Live check with real feeds running for a day (alerts sensible, no floods) — user step.
