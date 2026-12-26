# Areas the bot did not cover, or covered with low confidence

Written 2026-12-23. Rules are textbook versions fixed before any result was seen. "Held back" means the last 25% of the days,
reported separately. Results are after spread and overnight fees unless stated. Returns are simple daily models, not the validation lab.

## Summary
| Area | Result | Decision |
|---|---|---|
| Crypto trend, buy only | The only idea that held up in every check | Added as S15, paper only |
| Overnight fees | The bot missed them in several places (below) | Fixed |
| US indices: 200-day average, turn of the month, volatility sizing | Overnight fee of about 7.9% a year removes most of the gain | Do not add on CFDs |
| Currencies ranked against each other | Lost money, even without overnight fees in most versions | Do not add |
| Pairs trading | Near zero | Do not add |
| Short-term opening breakouts, intraday trend | No clear profit after the spread | Keep S6 and S6b on paper |
| Gold in Asian hours | Not distinguishable from luck when entered an hour after the reopen | Do not add |

## Crypto trend
Rule: own Bitcoin and Ethereum only while the price is above its level 28 days ago, sized to 20% yearly volatility, no borrowing.
Binance daily prices, August 2017 to December 2026, 0.15% cost each way.

| | Yearly return | Sharpe | Worst drop | Sharpe on held-back days |
|---|---|---|---|---|
| Rule above | 17.3% | 1.16 | 21% | 0.48 |
| Same rule, no volatility sizing | 47.9% | 1.06 | 62% | 0.64 |
| Just holding | 28.5% | 0.72 | 88% | 0.03 |

- Lookbacks of 7, 14, 28, 56, 90 and 180 days were all positive (Sharpe 0.62 to 1.19). Three times the cost left 0.89.
- The same positions shifted to random dates did worse in all 1,000 tries.
- It has faded: +18.8% in 2024, +3.2% in 2025 and -0.7% in 2026.
- Two coins that survived were chosen with hindsight, which flatters every number here.
- Published work also finds trend evidence in crypto, but reports that many versions fail after realistic costs, and that results
  are concentrated in rising markets
  ([study of trend and ranking strategies in crypto](https://acfr.aut.ac.nz/__data/assets/pdf_file/0009/918729/Time_Series_and_Cross_Sectional_Momentum_in_the_Cryptocurrency_Market_with_IA.pdf)).

### S15 in the bot's own backtester
Same rule with a protective stop, the account's risk limits, fees, spread and slippage. Trading starts in 2018.

| Stop | Total return | Sharpe | Worst drop | Trades |
|---|---|---|---|---|
| 4 ATR, at most 9% (used) | +42.3% | 0.64 | 7.8% | 244 |
| 4 ATR, with the account's 10% stop limit lifted | +24.9% | 0.78 | 3.8% | 236 |

- Both beat all 15 random-entry runs. Win rate about 35%.
- By year for the version used: 2018 -3.3%, 2019 +5.5%, 2020 +4.2%, 2021 +19.8%, 2022 -1.1%, 2023 +3.2%, 2024 +7.3%, 2025 +1.2%,
  2026 +0.8%. Much of the total is one year.
- A first version without the 9% cap took only 13 trades, because the account's safety rule refuses crypto stops more than 10% away.
  The cap was added after seeing that. The safety rule was not changed.

**Validation lab, 2026-12-24: not approved.** Nine checks passed and two narrowly failed.

| Check | Result |
|---|---|
| Held-back period (September 2024 to December 2026) | Passed: +1.7%, 54 trades, 0.24 R per trade |
| Walk-forward, settings chosen on earlier data only | Passed: +15.6% over 3.9 years, 3 of 4 years positive |
| After costs, and with costs doubled | Passed: profit factor 3.36, still +14.6% at double costs |
| Better than random entries | Passed: Sharpe 1.43 against 1.06 for the 95th percentile |
| Small setting changes, look-ahead, sample size, news | Passed |
| Not luck from many tries | **Failed: 0.84, needs 0.95** |
| Settings not over-tuned | **Failed: 22% chance of over-tuning, needs below 20%** |

- The held-back period was not fully unseen: the yearly results above were read before the lab ran.
- The settings grid was not cut down to get a pass. S15 stays on paper.

**Eight other coins, default settings, chosen before seeing results** (large in 2018, including ones that later lost over 80%):

| Coin | S15 total return | Trades | Holding the coin |
|---|---|---|---|
| BNB | +62.9% | 136 | +30,647% |
| ADA | +48.6% | 114 | -49% |
| ETC | +42.0% | 108 | -69% |
| TRX | +13.8% | 122 | +467% |
| XRP | +6.3% | 119 | +56% |
| EOS (to May 2025) | +6.1% | 110 | -94% |
| LTC | +3.6% | 145 | -84% |
| NEO | -6.8% | 130 | -96% |

Together in one account: +86.8% over nine years, Sharpe 0.44, worst drop 24.7%, 775 trades, 26% won, better than all 20 random-entry runs.
Seven of eight made money, but four of those gained under 15% in eight or more years. The rule mainly avoids crashes.

The bot's other strategies on the same two coins (daily, default settings, 20 random-entry runs):

| Strategy | Total return | Trades | Worst drop |
|---|---|---|---|
| S1 Turtle | +60.5% | 38 | 18% |
| S13 Multi-speed trend | +27.8% | 14 | 6% |
| S2 Time-series momentum | +13.5% | 10 | 9% |

All made money, but with far too few trades to approve any of them. The 10% stop limit also cut S13's trades.

## Overnight fees were missed (fixed 2026-12-23)
Read from the HFM demo on 2026-12-23. Buying a US index costs about 7.9% a year, and gold about 6.7%.

- **Indices:** the broker states the fee in the margin currency (MT5 swap mode 3). `connectors/mt5/mapping.py` did not support that
  mode and recorded "no fee", so backtests, plans and paper trades treated it as free.
- **Forex and gold:** the fee is stated in points. The backtester charged it, but trade plans (`planner/planner.py`) and the cost estimate
  (`risk/costs.py`) only counted fees stated in money, so a plan held overnight looked cheaper than it was.
- **Plans charged money-stated fees twice** in the simulated odds: once in the total costs and again for each night. Now once.
- One function, `swap_per_night` in `domain/sizing.py`, now serves plans, cost estimates and paper trades. The MT5 and MT4 connectors
  convert base-currency, margin-currency and yearly-interest fees. A type they cannot convert is logged. The cTrader connector now
  reads fees in pips or points, checked against its published message format only: no cTrader account was available. Yearly-percentage
  fees there are logged as not counted.
- **Wrong point values, found while checking the fees.** For 11 of 26 HFM demo symbols, the reported value of a price step disagreed
  with MetaTrader's own profit calculator: GER40 about 6% too low, UK100 22% too low, USA500 ten times too high, JPN225 about 1,600
  times too high. Trades would have been too large (GER40, UK100) or far too small. The MT5 connector now checks each symbol and uses
  the calculated value. MT4 has no such calculator, so it is not checked there. Saved contract details used in earlier tests predate this.
- Earlier index results in `how-institutions-trade.md` therefore look better than they should for trades held overnight. S14 closes
  the same day and is not affected.

## Every strategy on every market it suits (daily candles)
Run 2026-12-24 on the HFM demo's own history with corrected fees and point values, default settings, one shared account.
To go on to the validation lab, a strategy needs 100 trades, a profit factor of 1.15 after costs, and to beat 95% of 40 random-entry runs.

| Strategy | Total return | Trades | Profit factor | Random runs beaten | First stage |
|---|---|---|---|---|---|
| S4 Dip buying (three US indices) | +1.7% | 114 | 1.21 | 100% | **Passed** |
| S2 Time-series momentum | +10.0% | 277 | 1.23 | 65% | Failed |
| S9 Candle signal at support or resistance | -4.5% | 537 | 0.97 | 98% | Failed |
| S5 Bollinger band reversion | -6.9% | 52 | 0.56 | 20% | Failed |
| S13 Multi-speed trend | -9.1% | 231 | 0.83 | 8% | Failed |
| S10 Pullback continuation | -15.0% | 186 | 0.69 | 25% | Failed |
| S11 Breakout and retest | -31.8% | 471 | 0.72 | 0% | Failed |
| S3 Moving-average pullback | -32.9% | 392 | 0.60 | 0% | Failed |
| S1 Turtle | -34.5% | 399 | 0.58 | 0% | Failed |

**Full lab: S4 and S2 were both refused.**
- S4 on unseen data: +0.0%, profit factor 1.04, 29 trades. Doubling the costs makes it lose.
- S2 went to the lab although it failed the first stage. On the kept-back years it lost 0.5% over 146 trades, and on unseen data overall
  its profit factor was 1.01.

Two faults in the backtester were found here and fixed. A test ending at Friday's close left open trades out of the trade list, which showed
S2 with a profit factor of 0.79 instead of 1.23. One market without trades also cancelled the random-entry comparison for all the others.
Crypto results are not affected by the first, because that market never closes.

## The same strategies on 4-hour, 1-hour and 15-minute candles
Same method and the same bar to pass. Years tested: 4-hour 2010 to 2022, 1-hour 2021 to mid-2025, 15-minute 2023 to 2025. The final
quarter of each history was kept back and not looked at. The shorter the candle, the fewer years there are, so 15-minute results say least.

| Strategy | Candles | Total return | Trades | Profit factor | Random runs beaten | First stage |
|---|---|---|---|---|---|---|
| S6 Opening-range breakout (US indices) | 15 min | +16.8% | 1901 | 1.04 | 98% | Failed |
| S12 SMC five-box (currencies) | 15 min | +3.9% | 13 | 2.39 | 93% | Failed, too few trades |
| S8 Smart-money concepts | 1 hour | -2.1% | 39 | 0.81 | 75% | Failed |
| S8 Smart-money concepts | 15 min | -3.0% | 49 | 0.80 | 70% | Failed |
| S5 Bollinger band reversion | 15 min | -10.8% | 355 | 0.88 | 43% | Failed |
| S5 Bollinger band reversion | 4 hours | -11.3% | 270 | 0.83 | 8% | Failed |
| S5 Bollinger band reversion | 1 hour | -13.9% | 291 | 0.81 | 33% | Failed |
| S11 Breakout and retest | 4 hours | -22.4% | 2501 | 0.96 | 65% | Failed |
| S3 Moving-average pullback | 4 hours | -45.6% | 2376 | 0.90 | 55% | Failed |
| S11 Breakout and retest | 15 min | -48.4% | 3708 | 0.93 | 93% | Failed |
| S1 Turtle | 4 hours | -62.5% | 2174 | 0.81 | 3% | Failed |
| S10 Pullback continuation | 4 hours | -63.8% | 1380 | 0.74 | 3% | Failed |
| S9 Candle signal at support or resistance | 15 min | -70.6% | 2835 | 0.85 | 100% | Failed |
| S11 Breakout and retest | 1 hour | -71.6% | 3061 | 0.83 | 55% | Failed |
| S3 Moving-average pullback | 1 hour | -74.7% | 2915 | 0.80 | 85% | Failed |
| S9 Candle signal at support or resistance | 4 hours | -81.4% | 3063 | 0.80 | 10% | Failed |
| S9 Candle signal at support or resistance | 1 hour | -84.2% | 3142 | 0.78 | 90% | Failed |

None of these passed, so none went to the full lab. S6 came closest: it made money and beat almost every random run, but a profit factor
of 1.04 leaves about 4 cents of profit per dollar lost, which slightly worse fills would remove.

S9 on 15-minute candles beat every random run and made a small profit before costs, but costs were about 6.5 times that profit.

## US indices
USA100, USA500 and USA30 together, daily, from September 2018.

| Rule | Yearly | Sharpe | Held back |
|---|---|---|---|
| Hold | 3.8% | 0.29 | 0.18 |
| Above the 200-day average | 3.6% | 0.34 | -0.17 |
| Turn of the month (last trading day and next three) | 2.3% | 0.33 | 0.18 |
| Sized by volatility | 2.5% | 0.27 | -0.12 |

Without the overnight fee, holding USA500 made 11.5% a year. The published effects
([McConnell and Xu](https://rpc.cfainstitute.org/research/financial-analysts-journal/2008/equity-returns-at-the-turn-of-the-month))
belong to investors who own shares or funds, not CFDs.

## Currencies and pairs
Seven dollar pairs, monthly, long the top two and short the bottom two. Sharpe after costs: 1-month momentum -0.45, 3-month -1.09,
12-month -0.82, five-year value -0.32. Without overnight fees: -0.01, -0.60, -0.27 and +0.16.
[Menkhoff and others](https://www.bis.org/publ/work366.pdf) used many more currencies and warn that costs matter.

Pairs (60-day distance beyond 2, exit at the average), Sharpe after costs: AUDUSD-NZDUSD -0.24, EURUSD-GBPUSD +0.09,
USA500-USA30 -0.64, USA500-USA100 -0.74.

## Limits
- Today's overnight fees were applied to the whole history. Fees were lower when interest rates were near zero.
- About 25 rules were tried in this round, so one or two good-looking results are expected by chance.
- Not tested, because the data is missing: single stocks (momentum, earnings drift) and options. Interest-rate carry was
  tested later: see [market-links-and-carry.md](market-links-and-carry.md).
