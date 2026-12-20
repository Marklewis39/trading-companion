---
id: reading-the-odds
order: 9
title: Reading the bot's odds
minutes: 5
mistakes: [odds_surprise]
takeaway: Odds describe many repeats of a plan; one trade winning or losing says almost nothing about whether the odds were right.
quiz:
  - q: The plan shows 40% to reach the target. You lose. Was the bot wrong?
    options: ["Not necessarily; 60% of such trades lose", "Yes, completely", "Yes, the odds were 100%"]
    answer: 0
    why: Odds are about many repeats. A single loss is exactly what 40% predicts most of the time.
  - q: A plan wins 40% with targets twice the stop, after costs. Is that good?
    options: ["It can be, because it is above the break-even rate of about 33%", "No, anything under 50% loses", "Odds do not matter"]
    answer: 0
    why: With 2R targets you only need to win about one trade in three, plus costs.
---
## Where the numbers come from

- **Target reached first**: the share of 10,000 simulated price paths, built from this market's own recent
  behaviour, in which the target came before the stop.
- **Likely between**: the estimate itself has some uncertainty, so a range is shown.
- **Needed to break even**: the win rate this plan needs just to cover its losers and costs.
- **Chance of a net win** for a strategy idea: how often similar past setups made money after costs, as a range, with
  the number of setups it is based on.

## How to read them

Compare the chance with the break-even rate. A 40% plan with a 33% break-even has an edge; a 55% plan with a 60%
break-even does not. When the cautious end of a strategy's range is below break-even, the bot skips the idea and
writes down why.

## One trade is not a test

A good plan loses often and a bad plan wins sometimes. Judge the odds over dozens of trades. The trade debrief shows
what the odds said next to what happened so you can track this over time, and the app checks its own probabilities
against real results.

Simulations are estimates based on past behaviour, not promises about the future.
