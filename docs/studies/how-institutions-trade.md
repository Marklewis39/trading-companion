# How banks and funds trade, and what the bot can copy

Written 2026-12-20. Sources are linked. Test results come from this project's own lab on the user's MT5 broker history.

## Who earns what, and how
| Who | What they do | How often | Why they stay profitable |
|---|---|---|---|
| Big banks (JPMorgan) | Quote prices to clients and hedge the risk. US banks are restricted from betting their own money by the [Volcker Rule](https://www.federalreserve.gov/econres/feds/files/2019005pap.pdf) | Continuously | Client flow, spreads and fees. JPMorgan's Markets division took in $35.8bn in 2025 with 2 loss days ([10-K](https://www.sec.gov/Archives/edgar/data/19617/000162828026008131/jpm-20251231.htm)) |
| High-frequency market makers (Virtu) | Earn tiny spreads and hedge almost instantly | About 5.3 million trades a day in 2014 | One losing day in 1,238, although only 49% of positions closed at a profit in 2014 ([S-1](https://www.sec.gov/Archives/edgar/data/0001592386/000104746914002070/a2218589zs-1.htm), [2015 filing](https://www.sec.gov/Archives/edgar/data/0001592386/000104746915001003/a2219372zs-1a.htm)) |
| Trend funds (Man AHL, AQR) | Follow trends at several speeds across 50 or more markets, sized by volatility | Trends last days to months | Many small, unrelated bets. About 0.4 Sharpe per market, 0.76 for the portfolio after costs and fees ([AQR](https://www.aqr.com/insights/research/journal-article/a-century-of-evidence-on-trend-following-investing), [Man](https://www.man.com/insights/need-for-speed-trend-following)) |
| Index hedgers | Must trade with the day's move near the close | Daily | Not a profit strategy; it leaves a pattern others can trade ([Baltussen et al. 2021](https://www3.nd.edu/~zda/intramom.pdf)) |

Retail traders are on the other side: 74% to 89% of retail CFD accounts lose money
([ESMA](https://www.esma.europa.eu/sites/default/files/library/esma35-43-1135_notice_of_pi_decisions_on_cfds_and_binary_options.pdf)).

**The main lesson:** banks mostly do not profit by predicting prices. They are paid the spread that the user pays. That
cannot be copied from a retail account, however fast the bot is.

## What can be copied
| Habit | In the bot |
|---|---|
| Size by volatility | Already there: ATR stops with a fixed risk per trade |
| Hard loss limits and a kill switch | Already there (T16) |
| Count every cost | Already there: spread, commission, swap and slippage |
| Test before risking money, keep unseen data back | Already there (T14) |
| Trend at several speeds | New: S13 Multi-speed trend |
| Trade with late-day hedging | New: S14 Late-day momentum |
| Market making, high-frequency arbitrage | Not built: needs client flow or microsecond access |
| Ranking many markets against each other | Not built: strategies see one market at a time, and the paper evidence needs a broad set |

## Test results
Both new strategies were **not approved** and can only paper-trade.

| Strategy | Markets and period | After costs | Verdict |
|---|---|---|---|
| S13 Multi-speed trend | 7 markets, daily, 2010-2026 | -1.1% in total on $10,000; +5.5% on $100,000 | Failed. No better than random entries |
| S2 Time-series momentum (for comparison) | Same | -7.1% on $10,000; -4.5% on $100,000 | Loses money |
| S1 Turtle (for comparison) | Same | -11.7% on $10,000 | Loses money |
| S14 Late-day momentum | US500 and US30, 30 minutes, Sep 2021-Dec 2026 | +21.8% in total, drawdown 9.4%, 1,573 trades | Failed. Promising overall, but -3.5% on the last 15 months, which had been kept back |

- S14 beat all 30 random-entry runs and survived doubled costs. Nearly all profit came from US30; US500 was about flat.
  Costs took half of the gross profit. The authors of the paper warn that costs may make it unusable for many investors.
- S13's result does not contradict the published evidence: that rests on 50 or more markets, futures costs and no overnight
  swaps. Seven CFD markets with swaps are a different business.
- Account size matters. On $10,000 the smallest gold lot often risks more than the risk rule allows, so S13 made only 5 gold
  trades in 16 years, against 38 on $100,000.
- Yen markets were tested separately later the same day, once the backtester could convert their results to dollars at each
  day's rate (USDJPY and EURJPY, daily, 2011-2026, $10,000): S13 +0.3%, S2 +11.7%. S1 on USDJPY alone: -1.6%. S2 beat 29
  of 30 random-entry runs there, but it lost money on the other seven markets.
- S2 then went through the validation lab on yen (daily, 15 years of history, 2026-12-20): not approved. Walk-forward
  return: USDJPY +7.1%, EURJPY +0.1%, both +3.9%. The held-back period (March 2023 to December 2026) lost money in all
  three runs (-0.3%, -0.7%, -0.5%), and none beat the 95th percentile of random entries.

## When banks trade currencies, and what they hold (added 2026-12-23)
**Result: no new strategy was added.** None of the rules below made a reliable profit after the spread.

### What the research says
- The dollar tended to rise before the Tokyo, Frankfurt and London fixes and fall afterwards from 1999 to 2019, probably because
  banks hedge clients' demand for dollars. At the full quoted spread, average returns were negative in most windows
  ([Krohn, Mueller and Whelan](https://www.bankofcanada.ca/wp-content/uploads/2021/10/swp2021-48.pdf)).
- Prices partly reverse after the 4 pm London fix, most of all at month-end. After costs this lost money in many pairs
  ([Evans](https://mpra.ub.uni-muenchen.de/60171/1/MPRA_paper_60171.pdf)).
- Speculators' positions in the weekly Commitments of Traders (COT) report move with the same week's price but did not predict
  the next week ([New York Fed, 2004](https://www.newyorkfed.org/medialibrary/media/research/epr/04v10n1/0405klitpdf.pdf)).

### Our test: timing
Seven dollar pairs on the HFM demo, 15-minute candles, 2022-12-29 to 2026-12-23. Results are the average per trading day in
hundredths of a percent (bp), using the middle price.

| Rule | Before the spread | After the spread |
|---|---|---|
| Buy the dollar 02:00-08:15 New York (before the Frankfurt fix) | +0.8 | -1.0 |
| Sell the dollar 11:00-16:45 New York (after the London fix) | -0.5 | -2.5 |
| Buy the dollar 17:15-21:00 New York (before the Tokyo fix) | -1.4 | -5.0 |
| Trade against the last 15 minutes into the London fix, hold 1 hour, every day | -0.1 | -1.9 |
| The same, month-end only (48 days) | +2.2 | +0.5, too small and too few days to tell from luck |

Useful for timing any trade: 13:00-16:00 London is the busiest period, with 15-minute ranges of about 11 bp against 4 to 5 bp
late in the evening. Spreads were about 1.7 bp then and 4.9 bp in the hour from 22:00 London, when the trading day rolls over.

### Our test: COT positions
Seven currencies and gold, daily prices (from 2003 for EURUSD, from 2011 to 2018 for the others) to December 2026. Each report was
used a full week after its count date, and periods with delayed reports were left out.

| Rule | After the spread, 1 week | After the spread, 4 weeks |
|---|---|---|
| Bet against crowded speculators (top or bottom 10% of 3 years) | +0.1 bp | -8.8 bp |
| Follow speculators' 4-week change | -0.2 bp | +15.5 bp, but -10.5 bp on held-back data |
| Follow bank dealers at extremes | +4.7 bp | +10.8 bp |
| Follow hedge funds' 4-week change | -3.2 bp | +1.4 bp |

- No full-period result was distinguishable from luck (all t-statistics below 1.3; about 3 is a fair bar with this many rules).
- Following bank dealers looked good on the held-back 30% (+16.6 bp, t 2.3) but not before it (-0.5 bp). Measuring positions
  against a yearly average of open contracts, to remove the quarterly expiry effect, cut it to +6.0 bp (t 0.7).
- Speculators' weekly changes barely related to the next week's price in any market (correlations from -0.07 to 0.00).

### Limits
- Four years of 15-minute data and 48 month-ends are short. Swaps are not included; they would lower most COT results.
- MT5 records each candle's smallest spread, so real costs are higher than shown, mostly around the daily rollover.
- COT covers US futures only, a small part of currency trading. It does not show individual banks or their orders.
