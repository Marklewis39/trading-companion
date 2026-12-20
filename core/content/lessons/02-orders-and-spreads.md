---
id: orders-and-spreads
order: 2
title: Orders and spreads
minutes: 4
mistakes: [costly_trades]
takeaway: Every trade starts slightly negative because of the spread and fees, so small targets are eaten by costs.
quiz:
  - q: You buy EURUSD at 1.1002 while the sell price is 1.1000. If you close immediately, what happens?
    options: ["You lose the 0.0002 spread", "You break even", "You make 0.0002"]
    answer: 0
    why: You bought at the higher price and sell at the lower one. That gap is the spread.
  - q: Why does the bot refuse plans where costs are more than a quarter of the target?
    options: ["Costs make such trades lose over time", "The broker forbids them", "They are too slow"]
    answer: 0
    why: When costs eat a big share of every win, the odds needed to break even rise sharply.
---
## Two prices, not one

A market always shows two prices: the **bid** (what you get when you sell) and the **ask** (what you pay when you
buy). The gap between them is the **spread**. It is the broker's or the market's fee for trading with you.

A buy starts at the ask and is valued at the bid, so it begins slightly negative. Crypto exchanges add a fee on each
side instead of, or as well as, a spread. Holding a trade overnight can also cost a small **swap**.

## Order types

- **Market order**: trade now at the best price available.
- **Limit order**: trade only at a better price than now (buy lower, sell higher).
- **Stop order**: trade only once price moves through a level (buy higher, sell lower), used for breakouts.

## How the bot handles costs

The Trade Planner includes spread, commission and expected slippage in every number it shows. It refuses a plan
when costs are more than 25% of the target, and it warns when the spread is wide compared with your stop. That is
why a tiny target such as a few pips often comes back as "Blocked": after costs there is almost nothing left.

Practise on **paper** first: paper trades use live prices and the same costs, but no real money.
