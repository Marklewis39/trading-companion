# Connect your trading platform

Start with a **demo account**: real prices, pretend money. The app opens real-money accounts read-only.

**Never type your MetaTrader password into this app or send it to anyone.** The app does not ask for it. API keys go only
into the app's own key boxes, which keep them in Windows Credential Manager.

To open these screens again later: **Settings > Run setup again**.

![The step "Where prices come from" in setup](images/connect.png)

| You use | Go to |
|---|---|
| HFM, Exness or another MetaTrader 5 broker | [MetaTrader 5](#metatrader-5) |
| MetaTrader 4 | [MetaTrader 4](#metatrader-4) |
| Binance, Bybit, OKX, KuCoin or Kraken | [Crypto exchange](#crypto-exchange) |
| Alpaca (US shares) | [Alpaca](#alpaca) |
| cTrader | [cTrader](#ctrader) |
| Nothing yet | Choose **Live prices, no account** |
| Anything else | [Manual mode](#any-other-platform) |

## MetaTrader 5
1. Install MetaTrader 5 from your broker and open it.
2. Choose **File > Login to Trade Account**. Type your demo account's number and password there, choose the broker's demo server
   and tick **Save password**.
3. Look at the bottom right corner: it shows a ping in milliseconds when you are connected. "No connection" usually means the
   wrong server or password.
4. Press **Algo Trading** in the toolbar, so that it shows a green triangle. The app needs this to place demo trades.
5. In this app's setup choose **MetaTrader 5** with your broker's name, then finish setup. Leave MetaTrader open.

![Algo Trading switched on in the MetaTrader 5 toolbar](images/mt5-algo-trading.png)

**Not connecting?** After MetaTrader updates itself, its first connection can take several minutes. Wait, then restart the app.

## MetaTrader 4
1. Open MetaTrader 4 and log in to a demo account.
2. In setup choose **MetaTrader 4** and press **Test the connection**. The app adds its helper, TradeBridge.
3. Restart MetaTrader 4. In **Navigator > Expert Advisors**, drag **TradeBridge** onto any chart.
4. Tick **Allow live trading**, press **OK** and switch on **AutoTrading** in the toolbar.
5. In the **Account History** tab, right-click and choose **All History**.
6. Press **Test the connection** again.

This has been tested on a stand-in only, not yet on a real MetaTrader 4.

## Crypto exchange
Live prices need no key. To practise with an account:
1. Create an API key on the exchange's **testnet**. Allow reading and trading. **Never allow withdrawals**: the app refuses such a key.
2. In setup choose **Crypto exchange**, your exchange, and **Testnet (pretend money)**.
3. Paste the key and the secret, saving each one, then press **Test the connection**.

![Crypto exchange settings](images/crypto.png)

## Alpaca
1. Open a free account at alpaca.markets and switch to the **paper** account. It needs no deposit.
2. Create an API key there. Paper and real accounts have different keys.
3. In setup choose **Alpaca (US shares)** and **Paper account**, save both keys and press **Test the connection**.

Alpaca's keys cannot be limited to trading, so keep to the paper key.

![Alpaca settings](images/alpaca.png)

## cTrader
1. Sign in at openapi.ctrader.com and add an application. cTrader checks it first, which can take a few days.
2. Copy its client ID and secret.
3. Under **Playground**, choose trading access and create a token for a **demo** account.
4. In setup choose **cTrader** and **Demo account**, save the keys and press **Test the connection**.

## Any other platform
Choose **Any other platform (manual)**. The app works out the trade and its size; you place it in your own platform and tick it off.
Nothing is sent anywhere.

## Alerts on your phone
In setup's **Alerts** step, or **Settings > Phone alerts**:
- **ntfy** is the easiest: install the free app and subscribe to a long topic name that nobody can guess.
- **Telegram** needs a bot from @BotFather and your chat number.

![The Alerts step in setup](images/alerts.png)

Type back the code that arrives on your phone. Alerts never contain account numbers or balances.
