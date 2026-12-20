---
id: news-and-volatility
order: 8
title: News and volatility
minutes: 4
mistakes: [news_loss]
takeaway: Around big news, prices can jump past your stop; the bot pauses new trades then, and so should you.
quiz:
  - q: What can happen to a stop during a big news release?
    options: ["Price can jump past it and fill worse", "Nothing, stops are exact", "The stop is cancelled"]
    answer: 0
    why: When price gaps, the stop fills at the next available price, which can be worse than planned.
  - q: Volatility doubles. To keep the same money at risk, what changes?
    options: ["A wider stop and a smaller size", "A bigger size", "No stop"]
    answer: 0
    why: Bigger swings need wider stops; the size shrinks so the money at risk stays the same.
---
## Scheduled shocks

Interest-rate decisions, jobs reports and inflation data are released at known times. In the seconds around them,
prices can jump further than in a normal hour, and spreads widen.

When price jumps over your stop, the stop fills at the next price available. That is called a **gap** or
**slippage**, and it is why a loss can be a little bigger than planned.

## What the bot does around news

- The Watch tab shows the next important event for each market.
- New trades are paused shortly before and after high-impact releases.
- The planner warns when a plan's time limit includes a big release.

## Volatility

**Volatility** is how much a price usually swings. The expected range under the strategies box shows where price
stayed 80% of the time over the same number of bars in the past. It says nothing about direction.

When volatility rises, the bot widens stops to stay out of normal noise and reduces the size so the money at risk
stays within your rule.
