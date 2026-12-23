# T30 — Learn mode & coaching

**Phase:** 4 (basic explanations ship with T28 in phase 2) · **Depends on:** T20, T28, T29 · **Effort:** 5–6 days

## Goal
Make the app usable by someone with **little or no trading experience**, and make them a better trader over time. It does this by explaining every number, reviewing every trade, and teaching concepts at the moment they matter.

## Why
The user wants beginners to be able to trade with it *and learn*. The knowledge base shows retail traders mostly lose through poor sizing, no stops and behavioural biases. Learn mode targets exactly those.

## Features
1. **Explain everything.**
   - Every number and term in the panel has a tap-to-explain popover (one sentence, plus "learn more"). The texts come from a glossary file `content/glossary.yaml`, written in plain English: pip, lot, spread, stop loss, take profit, margin, leverage, R, drawdown, volatility, trend, range, support/resistance, news event, swap.
   - **"Explain like I'm new"** toggle: replaces jargon with plain sentences everywhere ("Stop loss 2,404.10" → "If gold falls to 2,404.10 the trade closes automatically, losing about $24").
2. **The "why" of each plan.** T28's verdict reasons link to short lessons ("Why a $50 target with a $10 stop rarely works").
3. **Trade debrief.** After each closed (paper or real) trade, a card shows:
   - plan vs reality: predicted odds vs the outcome;
   - R-multiple and whether the stop was respected;
   - what the market did, with a chart snapshot;
   - **one** lesson to take away.

   Debriefs are kept in the journal (T20).
4. **Weekly coach report** (plain language):
   - win rate vs breakeven;
   - average R;
   - rule breaks;
   - top reasons trades were rejected;
   - "you plan better at …";
   - one suggested focus for next week.

   Behaviour flags from the knowledge base: overtrading, revenge trading (a trade soon after a loss with larger size), moving stops, holding losers longer than winners.
5. **Lessons path** (`content/lessons/*.md`, 3–5 minutes each, with a tiny quiz):
   1. What moves prices;
   2. Orders and spreads;
   3. Lots, pips and money;
   4. Stops and targets;
   5. Risk per trade and why 1% matters;
   6. Trend vs range;
   7. Support/resistance;
   8. News and volatility;
   9. Reading the bot's odds;
   10. Psychology and the 10 common mistakes.

   Lessons unlock progressively. The app suggests a lesson when the user's own trades show the related mistake.
6. **Practice challenges** (paper only): e.g. "Make 10 paper trades risking ≤ 1% each and keep every stop". Progress is shown in the Learn tab. No real-money rewards or gamification of risk-taking.
7. **Skill level setting:** Beginner / Intermediate / Experienced.
   - Changes default explanations and which advanced fields are visible.
   - Beginner keeps live trading behind a 14-day paper period (overridable with the typed confirmation in T23).
   - **Never changes risk limits upward.**

## Acceptance criteria
- [x] 100% of numbers shown in the Plan, Trades and Watch tabs have a glossary entry (automated check).
- [x] Debrief generated within 5 s of a trade closing.
- [x] Behaviour detectors tested on synthetic journals (revenge trade, stop moved, overtrading).
- [x] Lesson content reviewed against the knowledge base; no claims of guaranteed profit anywhere (automated text check for banned phrases: "guaranteed", "risk-free", "can't lose").

## Pitfalls
- Don't lecture. Keep it to one lesson per debrief and keep the popovers short.
- Lessons must match what the bot actually does (e.g. the same risk rules).

## References
- Knowledge base: Retail traders lose by base rate and biases; Risk-management videos; YouTube courses summary.

## Status (2026-12-16): done

- **Content:** `core/content/`
  - `glossary.yaml`: 35 terms (every term in the spec, plus each number the panel shows). Each has one plain
    sentence (160 characters at most) and, where one exists, the lesson that explains it.
  - `lessons/01..10-*.md`: the ten lessons in the spec's order (plus `11-watching-a-live-trader.md`, notes from watching a live day trader). Each is 3 to 5 minutes long, with YAML front
    matter: id, order, title, minutes, the mistakes it covers, one takeaway and a 2 to 3 question quiz (answer
    and why). The rules quoted were checked against the code, and a test keeps them in step: 0.5% default risk
    (0.25% for beginners), the 2% hard cap, the 3% daily loss lock, 1.5R minimum reward, costs at most 25% of
    the reward, the cooldown after 2 losses, step-down halving, the 24-hour wait for risk increases, stops that
    only move closer, and the news gate.
- **Code:** `core/app/coach/`
  - `content.py`: loads the glossary and lessons (cached). `banned_phrases()` finds "guaranteed",
    "risk-free" and "can't lose", but lets negations pass ("not guaranteed", "nothing is guaranteed").
  - `behaviour.py`: detectors on the journal, each linked to a lesson:
    - revenge trade: within 60 minutes after a loss, with size or risk more than 1.2 times the previous trade;
    - moved stop: the engine tags `stop_moved=wider` when the final stop is further away than planned, or gone;
    - overtrading: days over the daily limit, or more than 3 times the usual day;
    - holding losers: losers held 1.5 times longer than winners, with at least 5 of each;
    - lost more than planned: worse than −1.1R (stop not honoured, or a gap);
    - closed early: a winner closed under 0.5R although the plan aimed for 2R or more.
  - `debrief.py`: `make_debrief()` builds the card for one closed trade:
    - plan vs reality: the predicted chance to reach the target (or `p_win`) against the outcome, saying one
      trade cannot confirm the odds, and flagging a surprise;
    - the R result and whether the stop was respected;
    - what the market did (best and worst excursion in R, time held);
    - a level snapshot (entry, stop, target, exit);
    - exactly one lesson, picked by priority.
  - `report.py`: `coach_report()` covers the past 7 days:
    - win rate against the break-even rate from the user's own average win and loss;
    - average R and net;
    - "you do better at…" (by session, symbol and weekday, when there is enough data);
    - behaviour flags and rule breaks;
    - the top reasons ideas were turned down;
    - one focus for next week and one lesson.
  - `progress.py`: `LearnStore` (`learn.db`):
    - lessons unlock in order, after a quiz scores 50% or better;
    - a lesson the user's own trades point at (a behaviour flag) opens early and is marked "Suggested for you";
    - three paper-only challenges ("Ten careful paper trades" at ≤ 1% risk with every stop kept, "Plan first",
      "Calm after a loss"), with progress from paper trades only, and no rewards.
- **Journal and engine:** a new `debriefs` table. The engine writes a debrief right after it records a
  closed trade (tested under 5 s; in practice it takes milliseconds). Trades now carry `predicted_p_target`, the
  planned risk share, the origin, and the moved-stop tag.
- **Skill level** (`app/api/setup.py`, `server.py`):
  - `GET /v1/setup` returns `skill` and `paper_days_left`.
  - Beginners practise on paper for 14 days after setup. Before then, going live needs the typed phrase
    "I ACCEPT THE RISK BEFORE 14 DAYS" (the 409 error says how many days are left).
  - Changing the level only ever lowers risk per trade, never raises it.
- **API:**
  - `GET /v1/learn/glossary`
  - `GET /v1/learn/lessons`, `GET /v1/learn/lessons/{id}` (409 while locked), `POST /v1/learn/lessons/{id}/quiz`
  - `GET /v1/learn/challenges`, `POST /v1/learn/challenges/{id}:start`
  - `GET /v1/learn/coach?days=`
  - `GET /v1/journal/debriefs`
- **Panel:**
  - `src/learn.tsx`: `LearnProvider` (glossary, lessons, skill level, plain mode), the `Term` popover (one
    sentence plus the lesson's name; opens towards the side with room), `ReasonWithLesson`, and a small safe
    Markdown renderer.
  - Every number in the Plan, Trades and Watch tabs is wrapped in a `Term`. "Explain like I'm new" (on by
    default for beginners) replaces the level rows with sentences such as "If the euro rises to 1.08714, the
    trade closes automatically, losing about $4.32."
  - Beginners do not see the advanced strategy box.
  - Each verdict reason shows the takeaway of the lesson that explains it.
  - The Trades tab shows debrief cards. The Learn tab has the weekly coach, the lessons path with quizzes,
    the challenges and the full glossary. Settings has a Learning card (level and plain mode).
- **Tests:**
  - `tests/coach/test_coach.py` (12): glossary and lessons, lessons matching the risk rules, a banned-phrase
    scan over the content, the core and the panel, each detector on synthetic journals, debrief content, a
    debrief written by the engine within 5 s, the coach report, unlocking and challenges.
  - API: the beginner 14-day lock and the never-raise rule (`test_setup.py`), and the learn routes
    (`test_panel.py`).
  - Vitest `src/learn.test.tsx` (7). The automated coverage check walks the rendered Plan (normal and plain),
    Trades and Watch tabs. Every `.num` element and every bare number must sit inside a `[data-term]` whose key
    exists in `glossary.yaml`. Other tests cover the popover, plain mode, the beginner view, debrief cards, the
    lesson and quiz flow, reason links and Markdown safety.
- **Checked in the preview:** the Learn tab (coach, lessons, quiz), the popovers, plain mode and the Settings card.
