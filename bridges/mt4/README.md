# MT4 bridge (MQL4)

`MQL4/Experts/TradeBridge.mq4` is a small Expert Advisor that lets the Trading Companion app use MetaTrader 4, which has
no interface for other programs. It only carries questions and answers: every decision, limit and permission stays in
the app. It needs **no DLLs**, opens no network connection and cannot move money.

## Set it up
In the app choose **MetaTrader 4** as your platform and press **Test the connection**: the app copies the helper into every
MetaTrader 4 it finds and compiles it. Then:

1. Restart MetaTrader 4 and log in to a **demo** account.
2. In the **Navigator** (Ctrl+N) open **Expert Advisors** and drag **TradeBridge** onto any one chart.
3. Tick **Allow live trading** and press **OK**. Leave "Allow DLL imports" off.
4. Switch on **AutoTrading** in the toolbar.
5. In the **Account History** tab, right-click and choose **All History**: the app sees only what that tab shows.

By hand: **File → Open Data Folder → MQL4 → Experts**, copy `TradeBridge.mq4` there and compile it in MetaEditor (F7).
Set `InpAllowTrading` to false if the app should look but never trade.

A real-money account is read-only in the app, whatever is ticked in MetaTrader.

## How it works
Both sides exchange small files in `%APPDATA%\MetaQuotes\Terminal\Common\Files\TradingCompanion\mt4\<login>`.

| File | Written by | What |
|---|---|---|
| `state.json` | helper | Heartbeat, account and Market Watch prices, at least every half second. Older than 5 s means "not connected" |
| `req_<id>.json` | app | One question, flat JSON with text values and an expiry time (`until`, UTC) |
| `res_<id>.json` | helper | `{ok, code, message, server_time, data}`; `code` is MetaTrader's own error number |

- **Nothing happens twice.** The helper deletes a question before carrying it out, and every order has its own magic number,
  looked up among open and closed orders before a new one is sent.
- **Nothing happens late.** A question past its expiry is refused, and questions left from before a restart are dropped.
- Both sides carry a protocol number. If they differ, the app says which side to update.

## Status
Tested against a stand-in terminal that answers the same files (`core/tests/connectors/fake_mt4.py`). The language was
checked with the MetaTrader 5 editor and stand-ins for MT4's own functions. **Not yet compiled or run in a real MetaTrader 4**: the PC
it was written on has none. Try it on a demo account first.
