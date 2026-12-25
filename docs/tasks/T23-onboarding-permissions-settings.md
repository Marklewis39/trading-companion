# T23 — Onboarding, permissions & settings UX

**Phase:** 5 · **Depends on:** T22 · **Effort:** 4–5 days

## Goal
A first-run experience that takes any trader — including a complete beginner — from install to a safely
configured paper account in about 5 minutes, and a permissions screen as clear as phone app permissions.

## Onboarding wizard
1. **Welcome** — what the app does and doesn't do; honest risk statement (most retail CFD accounts lose money) with "I understand".
2. **Experience level** — New / Some experience / Experienced → sets UI density and default risk (0.25% / 0.5% / 0.5%).
3. **Markets you care about** — Gold, Forex, Indices, Crypto, Stocks (icons).
4. **Connect a platform** — MT5 (auto-detect terminals; step-by-step with screenshots incl. "Enable Algo Trading"), MT4 (EA install helper),
   Crypto exchange (how to create a **trade-only** API key with IP whitelist — exchange-specific guides), cTrader/Deriv/Alpaca, or **Manual mode**.
   Recommend a **demo account** first.
5. **Your limits** — risk per trade, daily loss limit, max open trades — sliders with live examples
   ("With $1,000 and 0.5% risk, you'd lose about $5 per losing trade").
6. **Permissions** — see below; defaults to Paper + Suggest.
7. **Notifications** — desktop on; optional Telegram pairing.
8. **Done** — tour of Home, Ideas, Planner, kill switch.

## Permissions screen (per connected account)
Toggle list with plain explanations and icons: Read market data · Read account · Suggest trades · Trade with my approval ·
Trade automatically (locked until unlock conditions in T17) · Copy traders · **Withdraw — never available**.
Each toggle shows "what this allows" and "what the app will never do". Changes require confirmation; risk-increasing changes
apply after 24 h with a countdown; revoking applies instantly.

## Settings
Accounts & connectors (status, reconnect, remove + delete keys), risk limits, strategies autonomy, news filter windows,
notifications & quiet hours, data storage location & size, appearance, export/import settings, "Reset to safe defaults".

## Additions from the YouTube course review
- Onboarding step "**How often can you check the charts?**" → Once a day → D1 strategies; 2–3×/day → H4; more → H1; scalping (M1–M15) only for "Experienced" users after 30 days of paper trading (V2, V4).
- "**Realistic expectations**" card: it typically takes 12–18 months to become consistent (V2), most retail accounts lose money, and the app never promises monthly returns. Video claims like "5–10%/month" are shown as unsupported.
- Optional "**Write your trading plan**" step using the T12 Trading Plan builder (four sections).
- **Risk capital check** (video 6): "Is this money you could lose entirely without affecting rent, food or emergencies?" If the user says no, or the deposit is a large share of savings, the app recommends Paper mode and keeps live trading locked until they confirm.
- **Small-account explainer** (video 8): if the balance is too small for the minimum lot at typical stops, onboarding says so up front and suggests a cent/micro account or paper trading, instead of letting the user discover it through rejected trades.

## Additions from the Jarvis code review
- **Typed confirmation to go live.** Moving any account to Approve or Auto mode with real money requires typing `I ACCEPT THE RISK` (localised). The screen states the account, the maximum risk per trade and the daily loss lock. The confirmation is logged in the audit trail. The same confirmation is required after any risk-limit increase takes effect.
- **Cent account suggestion**: if the balance is under ~$500 and the broker offers cent accounts, the small-account explainer suggests one (via T03 detection and T16 conversion).

## Acceptance criteria
- [ ] Usability test: 3 novices finish onboarding unaided in < 10 minutes.
- [ ] A crypto key with withdrawal permission is rejected during onboarding with guidance.
- [ ] All permission changes audited (T20).
- [ ] "Reset to safe defaults" restores Paper mode and default limits.

## References
- ARCHITECTURE §6; T16 limits; T17 unlock rules.

## Status (light version for v1, 2026-12-14)
Built:
- **Real launcher** `python -m app.api.run` (what the desktop window starts). Data in `~/.trading-companion`
  (`$TC_HOME`). If setup chose MetaTrader 5 it attaches to the terminal already open and logged in (no password asked
  or stored); practice trades then run on the broker's real symbols, prices and history through
  `LivePaperBroker` (`core/app/connectors/paper/mirror.py`: every live tick fed in, read ten times a second, stops/targets trigger on
  real prices, FX rates from the same quotes, nothing ever sent to the live account). A real-money MT5 account is
  connected read-only (the connector's `allow_live` stays off). If MT5 can't be reached the app opens on practice
  prices and says why. Risk limits and permissions are shared between both price sources.
- **Onboarding wizard** (panel, shown until finished): welcome + honest risk statement and realistic-expectations
  card ("I understand" required) → experience (New = 0.25 % risk, Some/Experienced = 0.5 %) and how often you can
  check charts → markets (sets the watchlist) → price source (MT5 terminals found on the PC, or practice prices;
  demo account recommended; switching restarts the core) → limits with live money example, small-account check
  (smallest lot × typical stop vs your limit, cent-account hint under ~$500) and the risk-capital question (a "no"
  keeps real-money trading locked) → permissions → done/tour.
- **Permissions list** (wizard + Settings): each item says what it allows and what the app never does;
  "Withdraw or move money: Never".
- **Typed confirmation to go live**: Approve/Auto on a real-money account needs `I ACCEPT THE RISK`; the message names
  the account, the risk per trade and the daily loss lock; refused while the risk-capital answer isn't "yes"; audited.
- **Settings**: Run setup again; Reset to safe defaults (Paper mode; default limits, stricter at once, looser after
  24 h); all changes audited.
- Endpoints: `GET/PUT /v1/setup`, `GET /v1/setup/check`, `POST /v1/setup/reset`; `/v1/summary` reports the price
  source and whether setup is done.
- Tests: 10 core (`tests/api/test_setup.py`, incl. a launcher smoke test on an empty data folder), 2 UI.

Acceptance:
- [ ] Usability test: 3 novices finish onboarding unaided in < 10 minutes.
- [x] A crypto key with withdrawal permission is rejected (crypto connector, T05); the guide for crypto keys is in
      `docs/guides/connect.md`.
- [x] All permission changes audited (T20): mode changes, onboarding answers, reset, real-money confirmation.
- [x] "Reset to safe defaults" restores Paper mode and default limits.

Added 23 December 2026: the alerts step, the trading-plan step (choose a template, set the target and the trades per day;
the plan's ideas are shown on paper and have no vote in the bot's verdict) and the connection guides
(`docs/guides/connect.md`). MetaTrader 4 and cTrader have no screenshots yet, because neither has been tried for real.

Added 25 December 2026:
- **Raised limits:** when a raised risk limit takes effect, real-money trading waits in Paper until the user types the confirmation again.
  The text names the new limits. Practice and demo accounts are not affected.
- **Fast candles:** strategies on 1 to 15 minute candles trade only in the practice account until the user is "Experienced" and has 30 days
  of paper trading. Practising them is open to everyone, because that is how the 30 days are earned.

Not built: a free editor for the plan's entry rules, UI density by experience.
