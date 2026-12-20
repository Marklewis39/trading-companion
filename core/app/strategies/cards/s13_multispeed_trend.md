# Multi-speed trend

**Evidence:** Strong

## What it does
Once a day, compares a fast and a slow moving average at three speeds (8/24, 16/48 and 32/96 days). Each gap is divided by how much the market normally moves, so gold and EURUSD are judged on the same scale. It buys when the average score is clearly positive, sells when clearly negative, and closes when the score fades to zero. The 3 ATR stop makes positions smaller in wild markets.

## When it works
Long moves in either direction, such as inflation shocks, rate cycles and gold rallies. Mixing speeds means it is neither always early nor always late.

## When it fails
Sideways years, and sudden reversals after a long trend.

## Evidence
This is the approach large trend funds describe publicly: Man AHL says moving-average crossovers scaled by volatility have been its core trend model for about three decades. AQR's "A Century of Evidence on Trend-Following Investing" reports positive results in all 67 markets studied, about 0.4 Sharpe per market, and 0.76 for the whole portfolio after costs and fees. The higher figure comes from spreading across many markets.

## What to expect
A few trades a year per market, more losers than winners, and long flat spells. Use it across several unrelated markets or not at all.

Our own test (7 markets on one MT5 broker, 2010-2026) did not confirm the published results: it ended about flat after costs and did no better than random entries. The lab did not approve it.

All built-in strategies trade on paper only until the validation lab (T14) approves them on your own data and costs.
