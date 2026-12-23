# Opening-range breakout with gap check

**Evidence:** Experimental

## What it does
Marks the high and low of the first 15 minutes after the US stock market opens, on 5-minute candles. It trades a breakout only if:
- one candle closes outside the range;
- the next candle also closes outside;
- the two leave a price gap behind them, which shows a strong move.

The stop goes behind the breakout candle and the target is twice the risk. One trade a day at most.

## When it works
Days with a strong, one-sided move after the open.

## When it fails
Choppy days: the price leaves the range and comes straight back.

## Evidence
A trader who logged 59 days in public reported 23 wins and 19 losses with these rules. That is one person's own claim. In our first test on 17 months of Nasdaq and S&P 500 prices, the 15-minute version made about 0.01 times the risk per trade after the spread, which is no better than luck. The gap check did better than trading every breakout in 5 of 6 comparisons.

Two popular extras were tested on the same prices and left out. Waiting for a pullback into the gap made results worse on both markets. Trading only against the London session's move also made them worse.

## What to expect
About 37% winning trades in that test, and long losing runs: the worst dip was about 21 times the risk of one trade.

All built-in strategies trade on paper only until the validation lab (T14) approves them on your own data and costs.
