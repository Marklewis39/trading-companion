# Crypto trend (buy only)

**Evidence:** Moderate

## What it does
Once a day, compares a coin's price with its price 28 days earlier. It owns the coin while the price is higher and holds cash while it is lower. It never sells short. The stop is 4 ATR away but never more than 9%, because the account's safety rule refuses crypto stops wider than 10%. A stop closer in a wild market means it is hit more often.

## When it works
Long crypto rallies, such as 2021.

## When it fails
Sideways markets, where it buys and sells repeatedly at a small loss, and falls that are too fast for a daily check.

## Evidence
The bot's own backtest on Bitcoin and Ethereum (Binance daily prices, 2018 to December 2026, with fees, spread and slippage) made 42% in total over about eight and a half years, with a worst drop of 8%. It took 244 trades, won 35% of them, and beat all 15 random-entry runs. Position sizes were small: holding both coins would have made far more, with a worst drop of 88%. In a simpler model without a stop, every look-back from 7 to 180 days made money.

The validation lab did not approve it. It passed the held-back test, walk-forward, doubled costs and random entries, but narrowly failed two checks: that the result is not luck from many tries, and that the settings are not over-tuned.

## What to expect
Nearly half of the profit came from 2021. The effect has faded: +7% in 2024, +1% in 2025 and +1% in 2026. Both coins were picked knowing they had survived, which flatters the results. Brokers that sell crypto as CFDs often charge high overnight fees, so it suits an exchange account better.

All built-in strategies trade on paper only until the validation lab (T14) approves them on your own data and costs.
