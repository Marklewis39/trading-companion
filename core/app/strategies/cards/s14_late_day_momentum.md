# Late-day momentum

**Evidence:** Moderate

## What it does
At 15:30 New York time, measures how far a stock index has moved since the previous 16:00 close. If the move is at least half a typical day, it trades in the same direction and closes at 16:00.

## When it works
Days with a strong one-way move, when option dealers and leveraged funds must trade in the same direction to rebalance before the close.

## When it fails
Quiet days, late reversals, and any broker whose index spread is larger than the small average gain.

## Evidence
Baltussen, Da, Lammers and Martens (Journal of Financial Economics, 2021) found that the last 30 minutes follow the rest of the day across more than 60 futures from 1974 to 2020. Gao, Han, Li and Zhou (2018) found a related pattern in the S&P 500 ETF. Both studied exchange-traded products, whose costs are lower than a CFD's.

## What to expect
At most one trade a day, held for 30 minutes. Costs decide the outcome.

Our own test (US500 and US30 on one MT5 broker, September 2021 to December 2026) made 21.8% in total after costs, nearly all from US30, but lost 3.5% over the final 15 months that were kept back. The lab did not approve it.

All built-in strategies trade on paper only until the validation lab (T14) approves them on your own data and costs.
