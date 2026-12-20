---
id: stops-and-targets
order: 4
title: Stops and targets
minutes: 4
mistakes: [no_stop, lost_more_than_planned, closed_early]
takeaway: Decide the stop before you enter and leave it alone; a stop that is moved away from price is no stop at all.
quiz:
  - q: The trade goes against you and nears the stop. What should you do?
    options: ["Let the stop do its job", "Move the stop further away", "Remove the stop"]
    answer: 0
    why: Moving the stop away turns a small planned loss into a large unplanned one.
  - q: Your target is 2R. What does a result of +2R mean?
    options: ["You made twice what you risked", "You made 2%", "You made 2 pips"]
    answer: 0
    why: R is the amount you risk. +2R is twice that amount.
---
## The stop comes first

A **stop-loss** closes the trade automatically at a price you decide in advance. It is what turns "I hope it comes
back" into a small, known loss. The bot never sends a trade without one, and in this app a stop can only be moved
closer to price, never further away.

Place the stop where your idea is clearly wrong, for example beyond the last swing low for a buy, not at a round
number of dollars. Then let the size, not the stop, set the money at risk.

## R: the risk unit

The money you lose at the stop is **1R**. Results are measured in R so that trades of different sizes compare
fairly: +2R means you made twice what you risked, −1R means the stop was hit as planned.

## Targets

A **target** (take-profit) closes the trade with the profit you planned. The bot asks for at least 1.5R because
small targets are eaten by costs. Closing a winner far below the plan out of nervousness makes the maths fail: you
need many more winners to pay for each full loss.

## Why a $50 target with a $10 stop rarely works

A target five times further away than the stop is reached far less often. Without a real reason for price to travel
that far, most such trades end at the stop. The planner shows the odds so you can see this before you trade.
