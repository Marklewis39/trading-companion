---
id: risk-per-trade
order: 5
title: Risk per trade and why 1% matters
minutes: 5
mistakes: [oversized, revenge]
takeaway: Risking a small, fixed share of your account per trade is what lets you survive the losing streaks that always come.
quiz:
  - q: You risk 10% per trade and lose 7 in a row. Roughly how much is left?
    options: ["About half the account", "About 90%", "Nothing changes"]
    answer: 0
    why: 0.9 to the power of 7 is about 0.48. Seven losses in a row happen to good strategies too.
  - q: After a loss, should you trade bigger to win it back?
    options: ["No, keep the same small risk", "Yes, double the size", "Yes, remove the stop"]
    answer: 0
    why: Bigger size after a loss is revenge trading, one of the fastest ways to empty an account.
---
## Losing streaks are normal

A strategy that wins 45% of the time will, over a few hundred trades, very likely have a run of 7 or more losses in a
row. That is not bad luck; it is arithmetic.

## What different risk levels do

| Risk per trade | After 7 losses in a row |
|---|---|
| 0.5% | about 96.5% of the account left |
| 1% | about 93% left |
| 2% | about 87% left |
| 10% | about 48% left |

Losses are also harder to undo than they look: after losing half, you need +100% just to get back to the start.

## The bot's rules

- Default risk is 0.5% of the account per trade (0.25% for beginners). You can change it, but never above the
  hard cap of 2%.
- Trading stops for the day after a 3% loss, and after two losses in a row there is a short cooldown.
- After a run of losses the risk per trade is halved automatically until the next win.
- The bot also suggests recovery sizing: stay at half risk until the money lost in that run is earned back. This one
  is advice; you choose. It keeps a bad run small, but it does not improve your odds, and earning the money back
  takes longer.
- Increases to risk wait 24 hours; decreases apply at once.

The Goal planner shows the same idea with charts: the same strategy at 1%, 2%, 5% and 10% risk per trade. Bigger
risk can make a target come sooner in some futures, but it raises the chance of losing half the account far more.
