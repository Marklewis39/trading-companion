---
id: trend-vs-range
order: 6
title: Trend vs range
minutes: 4
mistakes: [wrong_regime]
takeaway: Trend strategies need trends and range strategies need ranges; the same idea fails in the wrong market.
quiz:
  - q: A market makes higher highs and higher lows. What is it doing?
    options: ["Trending up", "Ranging", "Trending down"]
    answer: 0
    why: Higher highs and higher lows define an uptrend.
  - q: Why does the bot sometimes skip a breakout setup?
    options: ["The market is ranging, where breakouts often fail", "It is tired", "Breakouts are banned"]
    answer: 0
    why: The bot checks the market type first. Breakouts in a range often reverse.
---
## Two kinds of market

- **Trend**: price makes higher highs and higher lows (up), or lower highs and lower lows (down).
- **Range**: price moves sideways between a floor and a ceiling.

Markets switch between the two. Strong trends are less common than most people expect; much of the time prices
drift sideways.

## Why it matters

Trend-following ideas (buy strength, ride it, exit slowly) make money in trends and lose small amounts again and
again in ranges. Range ideas (buy near the floor, sell near the ceiling) do the opposite and can lose big when a
trend starts.

## What the bot does

Every analysis starts by classifying the market: trend, range, or unclear, on more than one timeframe. Each
strategy in the library says which market type it needs, and it is switched off when the market does not suit it.
The Watch tab shows the daily trend for each market so you can see the big picture at a glance.

A useful habit: before any trade, say out loud which kind of market you are in and why your idea fits it.
