# Real-time feed: built-in robot or external app?

Measured on 18 and 19 December 2026 with the user's MT5 terminal. The market was closed on the day of the timing tests,
so read times are measured on Friday's recorded ticks and live delivery during trading is still to be observed.

## The question
A robot running inside MetaTrader (an Expert Advisor) is called by the terminal on each new tick. An external app has to
ask for prices. Does that make the external app too slow to analyse or trade on?

## What was wrong
The app was slow, but not because it is external. It asked for prices once a second and kept only the latest one.

| Friday, 3 hours | Price changes | Seconds with a change | Changes one look per second must miss |
|---|---|---|---|
| XAUUSD | 18,042 | 8,440 | at least 53% |
| EURUSD | 11,775 | 4,010 | at least 66% |
| US500 | 14,035 | 7,202 | at least 49% |

A missed spike matters: a practice stop touched and left between two looks was never triggered.

## What was built
- MT5 records every tick itself. The app now asks ten times a second for everything recorded since its last read.
- Ticks from all markets are applied in time order to practice stops and targets and to the news-shock detector.
- The chart draws the unfinished candle live, offers 1- and 5-minute candles and shows the last price's time.
- Cached chart readings and ideas are dropped about 2 seconds after a candle closes. They used to live for 2 to 5 minutes.
- Signals still use finished candles only. An unfinished candle can reverse, and a backtest cannot reproduce it.
- `GET /v1/feed` reports each market's last tick, its age, ticks per minute and the time per read.

## Delays, largest first
| Step | Time |
|---|---|
| Terminal to broker (MT5's own ping figure) | 227 ms |
| Waiting for the app's next read | 0 to 100 ms, 50 on average |
| Reading new ticks from the terminal | about 2 ms per market |

A built-in robot would remove the last two rows, roughly 50 ms, and keep the first. For ideas that last from 30 minutes to
months this does not matter. It would matter to a scalper, and then a server close to the broker (VPS, T25) helps more
than moving the code into MT5.

Staying external keeps the validation lab, news reading, several brokers and crypto exchanges, which MQL5 alone cannot
offer easily.

## Limits
- The first read of a market can take up to about 3 seconds while MT5 loads its tick store.
- After a gap of more than 2 minutes (PC asleep) the feed restarts from the current price.
- Price age compares the broker's clock with the PC's, so it includes any difference between them.

## Found along the way
At weekends the app could mistake the age of Friday's last price for the broker's time zone (about 1 start in 8). It would
then have shown old prices as live. An unusual time zone is now accepted only after prices are seen moving.
