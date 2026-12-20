# T29 — Compact companion panel & MT5 on-chart overlay

**Phase:** 2 · **Depends on:** T21, T28 (UI shell from T22 shared) · **Effort:** 5–7 days

## Goal
Let the bot live **beside** the trading platform, never covering it:
- a narrow, dockable **companion panel**;
- a collapsible **mini bar**;
- an **MQL5 overlay** that draws the bot's plan on the user's own MT5 chart.

See ARCHITECTURE §2c.

## Why
The user wants it to feel like an extension inside the platform, without blocking their own view of the chart.

## Companion panel (Tauri window)
1. **Sizes:**
   - **Panel** 360–440 px wide (default 380), full screen height;
   - **Mini bar** 56 px tall × 380 px, or a 56-px-wide vertical strip;
   - **Dashboard** (T22) opens as a separate, normal window only on request.
2. **Docking:** snap to the left or right screen edge on the monitor where MT5 is open, remembered per monitor layout. Drag to undock (floating).
3. **Window options:** always-on-top (default on in panel mode, off in dashboard), opacity 60–100%, click-through when the mini bar is idle (optional), global hotkey to show/hide (default `Ctrl+Alt+J`).
4. **Panel tabs** (icons plus labels; one column; no horizontal scrolling):
   1. **Plan:** the T28 form and result card (verdict colour, three odds bars, money at risk, buttons).
   2. **Watch:** watchlist with regime chip, trend arrows and next event; tap to plan a trade on that symbol.
   3. **Trades:** open positions with live P&L, distance to stop and target, and actions (move stop to breakeven, close; stops may only be tightened).
   4. **Learn:** T30 lessons and glossary.
   5. **Settings:** accounts, permissions, risk limits.
5. **Mini bar** shows: connection dot, mode badge (Paper/Suggest/Approve/Auto), total open P&L, next high-impact event countdown, and an alert badge. Click expands it to the panel.
6. **Notifications:** native OS toasts for verdicts ready, fills, stops hit and news warnings. They never steal focus from MT5.
7. **Accessibility:** minimum 14 px text, colour plus icon for every verdict (never colour alone), keyboard navigation, light and dark themes matching MT5's common colour schemes.

## MT5 on-chart overlay (`bridges/mt5/CompanionOverlay.mq5`)
1. **Indicator, not an Expert Advisor.** It can't trade, so it is safe to attach to any chart.
2. The core writes `Common\Files\companion\<symbol>.json` (atomic write: temp file then rename), containing:
   ```json
   {"v":1,"symbol":"XAUUSD","updated_utc":"…","plan":{"side":"buy","entry":2412.30,"stop":2404.10,"target":2420.50,
    "verdict":"caution","p_target":0.46},"zones":[{"from":2398.5,"to":2401.0,"kind":"support"}],
    "next_event":{"time_utc":"…","title":"US CPI"}}
   ```
3. The indicator polls every second (`OnTimer`). It draws:
   - horizontal lines for entry, stop and target, labelled with money values;
   - shaded rectangles for zones;
   - a vertical dashed line at the next event;
   - a small label "Bot: CAUTION 46%".

   All objects are prefixed `CMP_` and removed when the indicator is removed.
4. **Symbol mapping:** the chart symbol (e.g. `XAUUSD.m`) is mapped to the canonical name via a mapping file written by the core (T07 symbol registry).
5. **No DLLs and no web requests:** files only. Works with the "Allow DLL imports" setting off.
6. **Installer step (T23):** copy the `.ex5` into `MQL5\Indicators\` of the detected terminal data folder and show a 3-step "attach to chart" guide.

## Acceptance criteria
- [ ] On a 1920×1080 screen the panel uses ≤ 20% of the width; the mini bar ≤ 3% of the area.
- [ ] Always-on-top panel does not take keyboard focus from MT5 on update.
- [ ] Overlay draws, updates and cleans up on XAUUSD, EURUSD and an index CFD; it handles a broker suffix.
- [ ] Plan → overlay lines appear on the MT5 chart within 2 s.
- [ ] Usability: a first-time user completes "plan → simulate → paper trade" in the panel in < 3 minutes without help.

## Pitfalls
- Multiple MT5 terminals: detect each terminal's data folder. The common folder is shared, so file names include the account login.
- High-DPI scaling: test at 100%, 125% and 150%.
- Never write the overlay file faster than once per second (disk churn).

## References
- ARCHITECTURE §2b–2c; T22 (design system shared); T28 (plan data); MQL5 docs: `FileOpen` with `FILE_COMMON`, `ObjectCreate`, `OnTimer`.

## Status (v1 build, 2026-12-13)
- **Panel UI** (`desktop/`, React 19 + TypeScript + Vite; no heavy UI kit): mini bar (connection dot, mode badge,
  open P&L, next high-impact news countdown, alert badge, expand/collapse), header with the kill switch, tabs
  Plan (form → fill & simulate → verdict with icon + word, three odds bars, money at risk and reward, reasons,
  one-click suggestions, Paper-trade it / Place real trade with a confirmation repeating the risk / Simulate again /
  Cancel), Watch (live prices, daily trend, next event; tap to plan), Trades (approvals waiting for your OK,
  positions with live P&L and distance to stop/target, stop to breakeven, close with confirmation), Learn (short
  glossary until T30), Settings (accounts, mode with the Auto lock and typed phrase, risk limits with the 24-hour
  delay note). Dark and light themes, ≥ 14 px text, keyboard focus rings, reduced-motion respected.
- **Core glue** (`core/app/api/glue.py`): `PlanService` runs the planner on live data (bars, D1 trend, calendar
  events; broker suffixes resolved), sends plans through the execution engine (paper is always allowed; a real
  trade needs `confirmed`, which also counts as the approval in Approve mode), positions with P&L, watchlist and
  mini-bar summary. New endpoints: `planner/{id}:send`, `watchlist`, `summary`, `positions/{id}:breakeven|close`.
- **Overlay**: `bridges/mt5/MQL5/Indicators/CompanionOverlay.mq5` (compiles with 0 errors, 0 warnings) and the
  writer `core/app/bridges/overlay.py` (atomic, ≤ 1 write/s per symbol, `<login>_<broker symbol>.json`).
- **Demo core** `python -m app.api.devserver`: real API, engine, risk and planner on the paper broker with moving
  made-up prices, for building the UI without MT5.
- Checked in the browser pane at 400 × 860: plan → paper trade → Trades tab → breakeven → close; Watch with the
  user's real MT5 calendar events; Settings; mini bar; light theme. Tests: 10 core (overlay + panel endpoints),
  8 UI (Vitest).

Acceptance:
- [x] Panel ≤ 20% of a 1920-px screen at the default 380 px (19.8%); widening to the 440-px maximum gives 23%.
      Mini bar 56 × 380 px ≈ 1% of a 1080p screen.
- [x] Always-on-top without stealing focus: Tauri window (`desktop/src-tauri`) never calls `set_focus` on updates;
      shown only by the user (start, `Ctrl+Alt+J`). Builds with `cargo clippy` clean. Confirmed by the user on their
      laptop (2026-12-14): panel connects, paper trade, `Ctrl+Alt+J`, dock left/right/float, mini bar, always-on-top
      toggle and see-through slider all work.
- [ ] Overlay draws/updates/cleans up on XAUUSD, EURUSD and an index CFD with a broker suffix: needs a live MT5 check.
- [ ] Plan → lines on the MT5 chart within 2 s: writer is immediate and the indicator polls every 1 s; confirm live.
- [ ] Usability: first-time user, plan → simulate → paper trade in < 3 minutes.

Tauri shell (2026-12-14): frameless transparent window, dock left/right/float remembered per monitor layout, mini
bar 380 × 56, always-on-top toggle, see-through slider, global `Ctrl+Alt+J`, Windows notifications when the panel
is not in front, core started as a child process (`--port 0`, token over the stdout handshake, killed on exit,
stderr to `core.log`). Lesson: the venv, data and build folders moved from `%LOCALAPPDATA%` to
`%USERPROFILE%\.trading-companion`, because packaged apps (the Claude desktop app) get a private copy of
`%LOCALAPPDATA%` that other programs cannot see.

Follow-ups (2026-12-15): the panel joins a Windows job object with kill-on-close at start-up, so the core (and the
interpreter the venv launcher starts) ends with the panel even when the panel is force-closed or crashes; tested by
force-killing the panel. A floating panel is never taller than the screen, and the setup wizard's Back/Next stay
pinned at the bottom. Overlay verified live on the MetaQuotes demo (USDCHF and EURUSD charts); planning markets
quoted in another currency (USDCHF, USDJPY, crosses) now uses FX rates from live quotes instead of crashing.
