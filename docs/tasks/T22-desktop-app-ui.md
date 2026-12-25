# T22 — Desktop app UI (Tauri + React)

**Phase:** 5 · **Depends on:** T21 · **Effort:** 10–14 days

## Goal
A stylish, calm, beginner-friendly desktop app where a first-time trader understands every screen without
a glossary — and an experienced trader can open "Advanced" panels for depth.

## Design system
- **Stack**: Tauri 2, React 18, TypeScript, Vite, Tailwind CSS, shadcn/ui (Radix), TanStack Query, Zustand,
  TradingView Lightweight Charts, Framer Motion (subtle), lucide-react icons.
- **Look**: dark-first with light mode; deep navy background, soft cards with 16 px radius, one accent colour (teal),
  semantic colours: green = profit, red = loss, amber = caution — always paired with icons/text (colour-blind safe).
- **Typography**: Inter (UI), JetBrains Mono (numbers, tabular-nums).
- **Language rules**: plain words first, jargon second ("Stop-loss (your exit if the trade goes wrong)").
  Every number has a `?` tooltip. Risk always shown in money **and** %.
- **Accessibility**: WCAG AA contrast, keyboard navigation, reduced-motion option.

## Screens
1. **Home** — account cards (balance, equity, today's P&L, risk used vs limit as a progress ring), mode badge
   (Paper/Suggest/Approve/Auto), kill switch (big red, always visible in the header), market mood strip
   ("Gold: strong uptrend · EURUSD: ranging · BTC: high volatility"), upcoming news.
2. **Markets** — watchlist across all connected platforms; per-symbol card with regime, trend arrows for D1/H4/H1, next event,
   and a **"Why is it moving?"** panel (T08: last event and surprise in words, linked headlines, unusual-move flag).
3. **Chart** — Lightweight Charts with toggleable overlays (S/R zones, FVGs, order blocks, swing labels, indicators);
   "Explain this chart" panel giving a plain-language read; signal markers with rationale.
4. **Ideas (Signals)** — cards: symbol, direction, entry/stop/target, risk in $ and %, probability band (T27 format: 5-point band · sample size · breakeven after costs · method), evidence grade badge
   (Strong/Moderate/Experimental), "Why?" bullets; buttons: *Simulate*, *Approve*, *Skip*.
   **Trade ticket breakdown** (videos 6, 7, 9), always shown in this order:
   1. "Wrong if price reaches {stop}".
   2. "Cost of this trade if wrong: ${risk} ({risk%}) = 1R".
   3. "${risk} ÷ {stop pips} pips = ${per_pip}/pip → {lots} lots".
   4. "Capital used (margin/notional): ${notional}, which is not your risk".
   5. "Target {R}R → needs to win {breakeven}% of the time after costs".
5. **Planner** — goal form (capital, target, horizon, max loss, objective as 4 friendly cards); results: big probability numbers,
   feasibility badge, fan chart, histogram, suggestions with one-click "apply".
6. **Positions & Orders** — live P&L, distance to SL/TP, edit stops (tighten only), close/partial close.
7. **Strategies** — library with strategy cards, validation report cards (traffic lights), per-strategy autonomy setting, backtest runner.
8. **Copy Trading** — add trader (investor password/API/import), trader cards with verdict and red flags, copy settings, copy dashboard.
9. **Journal** — trade list, filters, trade replay, weekly review, notes.
10. **Settings** — accounts & connectors, permissions (T23), risk limits (with 24 h delay notice for increases), notifications, data, appearance.

## Steps
1. Scaffold Tauri app; sidecar launch & health handshake; auto-restart core on crash.
2. Build `packages/ui` design tokens + components (Card, Stat, RiskRing, EvidenceBadge, ProbabilityBar, FanChart, SignalCard).
3. Implement screens in the order: Home → Chart → Ideas → Positions → Planner → Settings → Strategies → Journal → Copy.
4. Real-time updates via WebSocket store; optimistic UI never used for orders (show true broker state).
5. Empty states that teach ("No ideas yet — the app is watching 6 markets. Ideas appear when a tested strategy finds a setup.").
6. Usability test with 3 people new to trading; fix anything they misread.

## Acceptance criteria
- [ ] A new user can connect a demo account, read a signal and understand its risk in < 5 minutes (usability test).
- [x] Kill switch reachable from every screen in one click.
- [x] No screen shows a number without units and a tooltip.
- [ ] Lighthouse-style accessibility checks pass; works at 1280×720 and 4K.
- [ ] App idle CPU < 2%; memory < 300 MB (excluding core).

## Pitfalls
- Don't gamify (confetti on wins, streak badges) — it encourages overtrading.
- Avoid red/green-only signalling.

## References
- ARCHITECTURE §3, §6; T15 planner output; T18 trader card.

## Status (2026-12-16): built; usability test and two measurements still to do

- **Window:** the full dashboard is a second window in the same app. "Open the full app" (window icon in the
  panel header) calls the new `open_dashboard` command in `desktop/src-tauri/src/lib.rs`. The window has a normal
  title bar, opens at 1280 × 800 (minimum 1024 × 640) and is not always on top. It talks to the same core as the
  panel. `cargo clippy` is clean. In a browser the dashboard is `?view=dashboard`. Its code, including the chart
  library, is loaded only in that window, so the panel stays small (panel 308 kB, dashboard 215 kB).
- **Stack (a deliberate change from the plan above):**
  - Kept T29's light stack: React 19, plain CSS design tokens and small hooks. No Tailwind, shadcn,
    TanStack Query, Zustand or Framer Motion.
  - Added TradingView Lightweight Charts 5.4 (Apache-2.0, its attribution logo kept). It is the only new
    dependency, and `npm audit` reports 0 vulnerabilities.
- **Screens** (`desktop/src/dashboard/`). Every screen has the header (connection, mode, open P&L, next news) and
  the large kill switch.
  - **Home:**
    - account cards: balance, equity, today's result in money and %, and a ring showing how much of today's
      loss limit is used, with the percentage written inside so it does not rely on colour;
    - the mode with a sentence explaining it;
    - the market mood strip;
    - news for the next 48 hours (past releases say "3 h ago" and give the surprise in words).
  - **Markets:**
    - the watchlist;
    - per market: the trend on each timeframe (arrow plus a word), volatility, the levels that matter, and
      "Why is it moving?";
    - "Why is it moving?" covers the last release in words (actual against expected, and whether that is
      usually good or bad for the currency) and an unusual-move flag (today 1.5 times a normal day's range or
      more). Linked headlines wait for T08 parts B–E.
  - **Chart:**
    - candles on M15, H1, H4 or D1, with five overlays you can switch on or off (the choice is remembered):
      support and resistance zones, gaps and order blocks (an SVG layer that follows zoom and scroll),
      structure labels and lines, the 50 and 200 moving averages, and strategy ideas (markers plus the latest
      idea's stop and target);
    - an "Explain this chart" panel in plain words;
    - the chart refits when the window is resized.
  - **Ideas:**
    - every watched market scanned with the strategy library (cached for 2 minutes);
    - cards with an evidence badge (icon and word), the probability band in T27 format and "Why?" bullets;
    - the trade ticket in the spec's order: wrong if …, cost if wrong = 1R, risk ÷ pips = money per pip →
      lots, capital used (which is not the risk), and the win rate the target needs after costs;
    - ideas below break-even are folded away. Skip hides an idea for the session;
    - **Simulate** opens the Planner with the idea's own stop and target and a time limit that fits its
      timeframe, then runs it.
    - There is no direct "Approve" on an idea, by design: every trade goes through the simulation first (T28),
      and you approve or paper-trade from the plan.
  - **Planner:** the Trade Planner next to the goal planner (T15).
  - **Positions & orders:** live P&L, distance to stop and target, stop to breakeven, **Tighten stop** (closer
    only; the engine refuses a wider stop), **Close part** or close all, pending orders, and approvals.
  - **Strategies:** the library with validation and backtest cards.
  - **Journal:**
    - closed trades, filtered by period, market, account and result;
    - the weekly review;
    - per trade: the debrief, your own note (saved), and "Replay on the chart" (entry, stop, target and exit
      lines on the trade's market);
  - **Learn:** T30, without the duplicated tools.
  - **Copy trading:** an empty state explaining what T18/T19 will add; nothing is copied.
  - **Settings:** as in the panel.
- **Panel too:** Tighten stop and Close part on each position, and the shared `KillSwitch` component.
- **Core** (`core/app/api/dashboard.py`, read-only):
  - `GET /v1/home`
  - `GET /v1/calendar?hours=`
  - `GET /v1/markets/{symbol}`
  - `GET /v1/chart/{symbol}?timeframe=&count=`: bars, moving averages, the chart reading's drawings with
    times, idea markers and the explanation.
  - `GET /v1/ideas?timeframe=`: ideas with the ticket at the user's risk per trade; pip size honours the
    broker's pip override.

  Changes to existing routes:
  - `POST /v1/positions/{id}:stop` (tighten only)
  - `POST /v1/positions/{id}:close?lots=` (partial close)
  - `PUT /v1/journal/notes/{id}`; the journal returns the notes.
  - The Trade Planner request takes optional `stop` and `target`, so an idea is simulated with its own levels.
    A stop or target on the wrong side blocks the plan with a reason.
- **Also fixed:**
  - "1 trades" in the weekly review;
  - the light theme's green, amber and teal now reach 4.5:1 contrast on every background;
  - the verdict reason "Target is only 0.28x the risk" now links to the stops lesson;
  - the token is removed from the address bar without dropping `?view=dashboard`.
- **Tests:**
  - core `tests/api/test_dashboard.py` (8): home cards, chart with overlays, market detail, calendar and
    surprise wording, ticket numbers and order, ideas with tickets and the cache, tighten stop / partial close /
    notes, and planner overrides;
  - Vitest `src/dashboard.test.tsx` (8):
    - the kill switch opens its confirmation with one click on all 11 screens;
    - the number-coverage check (every number inside a glossary term that exists) on Home, Markets, an idea
      card and the Journal;
    - Ideas → Planner with the idea's levels;
    - the chart's series, lines, markers and toggles;
    - WCAG AA contrast of every text and signal colour on every background, in both themes.
- **Checked in the preview** at 1280 × 720 and 3840 × 2160: all screens, Simulate, the replay. Idle in the
  browser: 39 MB of JavaScript memory, and no long tasks in 15 s.

Still open:
- The usability test with 3 people new to trading (first criterion).
- Accessibility: contrast, roles, labels and keyboard use are in place and tested, but no Lighthouse run has been
  done yet.
- Idle load of the installed app, measured 2026-12-25 over 30 s with the panel open, without the core: 1.1% of one core and
  152 MB of private memory. The working sets add up to 339 MB, which counts memory shared between its processes several times.
  Whether the 300 MB limit is met depends on the measure. The dashboard window was closed.
- A per-strategy autonomy setting is not built: strategies are paper or approved through the validation lab.
- Fixed 2026-12-24: the replay of an older trade now shows the candles of that time (see T20).
