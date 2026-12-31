# Weak-close bounce

**Evidence:** Experimental

## What it does
Once a day, checks where a stock index closed within its range for that day. If it closed in the lowest fifth, it buys. It sells after the first day that closes higher in its range. The stop is 2 ATR away. It never sells short.

## When it works
Nervous markets that fall sharply for a day and then recover, such as 2025 and 2026.

## When it fails
Long declines, such as 2022, where one weak day follows another. The index can also open below the stop.

## Evidence
Published research on index funds found that weak closes were followed by a bounce, and that the effect is about half as strong since 2013.

In the bot's own backtest on three US indices (broker daily prices, September 2018 to December 2026) it only broke even: 789 trades, 58% won, and all of the profit went to spread, slippage and overnight fees. The Nasdaq 100 did best; the S&P 500 and the Dow lost a little. It beat all 15 random-entry runs.

## What to expect
Many small wins and fewer, larger losses. Long quiet or falling stretches lose money: 2020 to 2022 and 2024 were losing years. Costs decide whether it pays, so it is only worth watching on paper.

All built-in strategies trade on paper only until the validation lab (T14) approves them on your own data and costs.
