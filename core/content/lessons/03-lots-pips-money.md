---
id: lots-pips-money
order: 3
title: Lots, pips and money
minutes: 4
mistakes: [oversized]
takeaway: The lot size, not the market, decides how much money each pip is worth to you.
quiz:
  - q: On EURUSD, 1 standard lot moves about how much per pip?
    options: ["About 10 US dollars", "About 1 cent", "About 1,000 dollars"]
    answer: 0
    why: 100,000 euros times 0.0001 is about 10 dollars per pip.
  - q: Is margin the money you can lose on a trade?
    options: ["No, the stop and the size decide the loss", "Yes, always", "Only on gold"]
    answer: 0
    why: Margin is a deposit the broker holds. Your loss is set by the distance to the stop and the lot size.
---
## Pips

A **pip** is the usual small step of a price: 0.0001 for most currency pairs, 0.01 for yen pairs, and the broker
decides the step for gold, indices and crypto. Profits and losses are counted in pips (or points) times the size.

## Lots

The **lot** is the trade size. One standard lot of EURUSD is 100,000 euros, so each pip is worth about 10 US dollars.
0.10 lots is about 1 dollar per pip and 0.01 lots (a micro lot) about 10 cents.

## From pips to money

Money lost at the stop = distance to the stop in pips × money per pip × lots.

This is how the bot sizes every trade: it starts from the most you allow yourself to lose, measures the distance to
a sensible stop, and works out the lot size. If even the smallest lot the broker allows would risk too much, the bot
tells you instead of trading.

## Margin is not risk

**Margin** is a deposit the broker holds while the trade is open. Leverage makes it small, which can make a trade
look cheap. Your real risk is the money lost if the stop is hit, and that is what the panel shows in red.
