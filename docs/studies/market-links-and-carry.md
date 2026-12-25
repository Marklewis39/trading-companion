# Links between markets, and interest-rate carry

Written 2026-12-25. Each rule was fixed before its result was seen and run once. "Held back" means the last 25% of the days or
months, reported separately. These are simple models, not the validation lab.

## Summary
| Idea | Result | Decision |
|---|---|---|
| Trade gold, USDJPY, USDCAD or AUDUSD from a linked market's last 20 days | The links are real in the same week, but do not say what comes next | Do not add |
| Falling bond yields as a reason to hold shares | No better than holding, or than the shares' own trend | Do not add |
| Interest-rate carry | Worked well before 2008, weak since. On HFM's fees it lost money | Do not add |

## Links between markets
### They are real, but they change
Correlation of weekly changes, lowest and highest calendar year up to 2024, then the last two years:

| Pair | Up to 2024 | 2025 | 2026 |
|---|---|---|---|
| Gold and the US 10-year real yield (from 2018) | -0.23 to -0.71 | +0.27 | -0.23 |
| Gold and the dollar index (from 2018) | -0.27 to -0.69 | -0.38 | -0.39 |
| USDJPY and the US 10-year yield (from 2010) | +0.21 to +0.76 | +0.02 | +0.23 |
| USDCAD and oil (from 2010) | -0.09 to -0.68 | +0.09 | -0.12 |

RBC reports the same break for gold and real yields: a correlation of 84% in size from 2005 to 2021, 3% in 2022-2023 and 7% since 2024
([RBC](https://www.rbcwealthmanagement.com/en-us/insights/golds-regime-change)). It measures differently, so the figures do not
match ours. Oil has been found to help predict the Canadian dollar at daily frequency, but the effect is short-lived and absent in monthly data
([Ferraro, Rogoff and Rossi](https://www.nber.org/papers/w17998.pdf)).

### They did not predict
Rule: look at the linked market's change over 20 days, then buy or sell in the direction the link suggests. Always in the market, except
"both agree". HFM daily prices, today's HFM overnight fees and recorded spreads. "Shifted" is the share of 1,000 random date shifts of the
same positions that did worse; 95% is the bar.

| Rule | Sharpe before costs | After costs | After costs, held back | Shifted |
|---|---|---|---|---|
| Gold against the real yield | 0.19 | -0.17 | -0.21 | 77% |
| Gold against the dollar | 0.33 | -0.01 | 0.71 | 90% |
| Gold, only when both agree | 0.39 | 0.11 | 0.52 | 92% |
| USDJPY with the US 10-year yield | -0.07 | -0.52 | -0.62 | 40% |
| USDCAD against oil | -0.05 | -0.27 | -0.88 | 46% |
| AUDUSD against the VIX | 0.19 | 0.09 | -0.03 | 77% |

- None reached 95%.
- Simply holding gold had a Sharpe of 0.84 before fees over the same days, so the better held-back gold results mostly reflect a rising market.
- The dollar index is published weekly. The test assumed it was known the next day, which flatters both rules that use it.
- Federal Reserve daily rates from 1999, before costs: USDJPY 0.08, USDCAD 0.01, AUDUSD 0.21 (68%, 54% and 87% of shifts beaten).
- Gold and real yields on monthly average prices from 2003, skipping a month: 0.13, and -0.09 on the held-back months.

### Bond yields and shares
[Pitkäjärvi, Suominen and Vaittinen](https://research.vu.nl/en/publications/cross-asset-signals-and-time-series-momentum/) found that rising
bond prices predict rising shares across 20 countries. One-country check: Nasdaq Composite, monthly from 1972, above the cash rate, without
dividends or costs.

| Rule | Yearly | Sharpe | Worst drop |
|---|---|---|---|
| Hold | 7.0% | 0.34 | 78% |
| Up over 12 months | 6.9% | 0.42 | 52% |
| 10-year yield lower than a year ago | 5.3% | 0.36 | 75% |
| Both | 4.5% | 0.40 | 41% |

This does not disprove the paper, which spreads across many countries. It gives no reason to add a yield rule for US indices here.

## Interest-rate carry
Rule: each month hold the three currencies with the highest 3-month interest rate and sell the three with the lowest. July 1999 to November
2026, 0.02% per trade. HFM's seven are EUR, GBP, JPY, CHF, AUD, NZD and CAD, plus the dollar.

| Version | Yearly | Sharpe | Worst drop | Sharpe to 2007 | Sharpe from 2010 |
|---|---|---|---|---|---|
| Ten currencies, full interest received | 3.3% | 0.45 | 30% | 1.36 | 0.18 |
| Ten currencies, price moves only | -0.1% | -0.01 | 42% | 0.64 | -0.22 |
| HFM's seven, full interest | 2.7% | 0.38 | 29% | 1.17 | 0.12 |
| HFM's seven, 1% a year broker cut on each position | 1.0% | 0.14 | 38% | 0.90 | -0.14 |
| **HFM's seven, on HFM's terms** | **-0.5%** | **-0.07** | **46%** | 0.51 | -0.29 |
| HFM's terms, out of the market when the VIX is above 25 | -1.3% | -0.22 | 51% | 0.41 | -0.43 |

- Betting on or against the dollar as a whole by the average rate gap: 0.31 with full interest, 0.11 on HFM's terms.
- With full interest, ten-currency carry lost 25.7% in 2008. Its worst month was -10.5%.
- Over the whole period all the profit came from interest, none from price moves. A broker that keeps the interest removes the reason for the trade.
- Published work agrees: a refined carry strategy's Sharpe fell from about 1.08 before the 2008 crisis to 0.25 after it
  ([study](https://www.sciencedirect.com/science/article/abs/pii/S1042443121001670)), and carry is prone to sudden losses
  ([Brunnermeier, Nagel and Pedersen](https://www.nber.org/papers/w14473.pdf)).

### What HFM pays and charges
From the HFM demo's contract details, percent a year. "Rate gap" is what a buyer should earn at market interest rates.

| Pair | Rate gap | Buyer | Seller |
|---|---|---|---|
| USDJPY | +2.3 | 0 | -5.5 |
| USDCHF | +4.2 | 0 | -6.3 |
| GBPJPY | +1.9 | 0 | -5.2 |
| EURJPY | +0.2 | 0 | -4.3 |
| USDCAD | +1.6 | 0 | -2.4 |
| AUDUSD | +0.7 | 0 | -1.4 |
| EURUSD | -2.2 | -2.5 | 0 |
| EURGBP | -1.7 | -2.5 | 0 |
| NZDUSD | -1.0 | -2.5 | 0 |
| GBPUSD | -0.5 | -1.3 | -0.8 |

**None of these ten pairs pays interest to either side.** Selling yen or Swiss franc pairs overnight is the expensive case. Other account
types or brokers may differ: check the swap before relying on it.

## What this means for the bot
- No new strategy. The bot already counts these fees in plans and tests, and S7 already marks down trades that pay them. On this account S7
  can only mark down, never up.
- Links between markets are useful for explaining a move and for combined risk, which already uses measured correlations. They are not a signal.

## Limits
- Today's HFM fees were applied to all years of the links test. The carry test on HFM's terms used the real rate gap of each month plus 1% a
  year where a fee is due, and no credit.
- HFM gold prices start in September 2018, a mostly rising market.
- Euro area and UK interest rates stop in January 2026 and were held flat after that. Japan before April 2002 was taken as 0.1%.
- Fifteen main variants were tried, plus four longer-history checks and the share comparison. One or two good-looking results are expected by chance.

Data: [FRED](https://fred.stlouisfed.org/) (yields, dollar index, oil, VIX, currencies, Nasdaq, 3-month rates), a public monthly gold series,
and HFM demo prices.
