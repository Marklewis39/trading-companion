# MT5 bridge (MQL5)

Code that runs inside MetaTrader 5. Nothing here can open a trade itself; only `TradeGuard` can close one. The panel's
buttons ask the app, which places the trade after its own risk checks, on a demo account only.

## `MQL5/Scripts/TC_CalendarExport.mq5`: news calendar export (T08)
Copies MT5's free built-in economic calendar (with forecasts from May 2017) into a file the app reads.

1. Copy `TC_CalendarExport.mq5` into your terminal's `MQL5\Scripts` folder
   (MT5: **File → Open Data Folder → MQL5 → Scripts**) and compile it in MetaEditor (F7).
2. In MT5's **Navigator** (Ctrl+N) → **Scripts**, drag **TC_CalendarExport** onto any chart → **OK**.
3. The **Experts** tab at the bottom shows `TC_CalendarExport: wrote N events…`.

By default it exports the last 120 days and the next 14 (about a minute). For surprise statistics the app
also wants history: set **InpFrom** to e.g. `2017.05.01`. The first history run is slow (MT5 downloads the
calendar month by month, newest first); progress shows on the chart. Stopping a run keeps the previous file.
The app merges every export into its own database, so history builds up across runs.

The file is `%APPDATA%\MetaQuotes\Terminal\Common\Files\tc_calendar.csv`. Run the script again to refresh
it (the app reminds you when it is more than a day old; T21 will run it automatically).

Values are written raw (×1,000,000, `LONG_MIN` = not published yet) with trade-server times; the app converts
them and turns server time into UTC using your broker's clock convention.

## `MQL5/Indicators/CompanionOverlay.mq5`: the bot's plan on your own chart (T29)
An **indicator**, not an Expert Advisor: it cannot place trades itself, uses no DLLs and makes no web requests.
It draws the latest plan for the chart's symbol: entry, stop and target lines labelled with money, support and
resistance zones, a dotted line at the next news event, and a "Bot: CAUTION 46%" label (greyed once the plan is
more than 2 minutes old). Removing the indicator removes everything it drew (all objects start with `CMP_`).

1. Copy `CompanionOverlay.mq5` into your terminal's `MQL5\Indicators` folder
   (**File → Open Data Folder → MQL5 → Indicators**) and compile it (F7).
2. In the **Navigator** → **Indicators**, drag **CompanionOverlay** onto the chart → **OK**.
3. Plan a trade on that symbol in the companion panel: the lines appear within about a second.

It reads `%APPDATA%\MetaQuotes\Terminal\Common\Files\companion\<account login>_<chart symbol>.json`,
written by the core at most once a second. The file name uses your broker's own symbol name (e.g. `XAUUSD.m`)
and your login, so suffixes and several terminals on one PC work without any mapping.

**The panel's buttons** (the app must be running):
- **Best strategy** checks the strategies that suit this market and the chart's candles, picks the best setup and
  names it, or says NO TRADE. **Plan a buy** and **Plan a sell** use your own direction.
- **Place this trade** appears under a plan that passed the risk checks. Press it twice within 5 seconds. A plan is good
  for 2 minutes. Real-money accounts are refused: use the app.
- **More** appears when the chart is too short for all the text: it turns to the next part.
- Capital and profit wanted come from the indicator's settings (**Ctrl+I** -> CompanionOverlay -> **Inputs**).
- The time limit follows the chart: 2 hours on M1 and M5, 8 hours on M15 and M30, 2 days on H1, 20 days on H4 and D1.

## `MQL5/Experts/TradeGuard.mq5`: closes the bot's trades on time if the app is down
An **Expert Advisor** that can only close. Some strategies end their trades by the clock (the opening-range and
late-day ones at 16:00 New York). If the app has not closed such a trade two minutes after its time, the guard does.

It closes a trade only on a **demo account**, only with the app's own number (magic), and only when the app listed
that exact position in `Common\Files\companion\guard_<account login>.txt`. The file stays when the app closes.

1. Copy `TradeGuard.mq5` into `MQL5\Experts` and compile it (F7).
2. In the **Navigator** -> **Expert Advisors**, drag **TradeGuard** onto **one** chart, any symbol. On the **Common**
   tab tick **Allow Algo Trading** -> **OK**. The **Algo Trading** button in the toolbar must be on too.
3. The bottom left of the chart shows `Trade guard: on, ...`. Red text says what is blocking it.

It needs MT5 open, the PC awake and the internet working. Exits that depend on prices (daily strategies) are not
covered: those trades keep their stop at the broker.
