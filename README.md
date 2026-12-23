# Trading Companion (personal use, v1)

A personal trading assistant that sits beside your trading platform:
- it analyses markets and plans each trade with you;
- it simulates the trade before you risk money;
- it trades only with your permission and inside strict risk limits.

**It cannot guarantee profit.** It aims to be disciplined, careful and honest about the odds.

## Platforms
| Platform | What works | Checked against |
|---|---|---|
| MetaTrader 5 (HFM and other brokers) | Prices, demo trading | A live demo account |
| MetaTrader 4 | Prices, demo trading through [a small helper](bridges/mt4/README.md) | A stand-in terminal only |
| Crypto exchanges (Binance, Bybit, OKX, KuCoin, Kraken) | Prices, testnet trading | Live public prices of Binance and Bybit; trading on a stand-in exchange |
| Deriv | Prices only | Live prices |
| Alpaca (US shares), cTrader | Prices, paper or demo trading | Stand-in servers only |
| Any other | Manual mode: the app writes a trade ticket, you place it | In the app |

Every platform also has a practice account with pretend money. **Real-money accounts are read-only.**

- Connect your platform, step by step: [docs/guides/connect.md](docs/guides/connect.md)
- Architecture: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Build tasks: [docs/tasks/00-README.md](docs/tasks/00-README.md)
- Knowledge base: [reports/Trading bot knowledge base.md](reports/Trading%20bot%20knowledge%20base.md)

## Developer setup (Windows)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1          # core + dev tools
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -WithMt5 # + MetaTrader5 package
powershell -ExecutionPolicy Bypass -File scripts\check.ps1          # lint, types, tests
```

The Python virtual environment is created in `%USERPROFILE%\.trading-companion\venv`, outside OneDrive, so it isn't
synced. The app's data (journal, settings, calendar) lives in `%USERPROFILE%\.trading-companion` too.

## Install without developer tools
`scripts\build.ps1` makes one setup file that needs no Python, Node or Rust on the PC it is installed on. Running on a
server day and night: [docs/VPS.md](docs/VPS.md).

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1
```

## Browser extension
A side panel for Chrome and Edge that shows the bot's analysis beside your chart:
[desktop/extension/README.md](desktop/extension/README.md).

## Layout
| Folder | What |
|---|---|
| `core/` | Python engine (domain model, connectors, analysis, planner, risk, execution) |
| `bridges/mt4/` | MQL4 helper that runs inside MetaTrader 4 |
| `bridges/mt5/` | MQL5 code that runs inside MetaTrader 5 (chart overlay, calendar export) |
| `desktop/` | Companion panel app (Tauri + React), from phase 2 |
| `docs/` | Architecture, task specs, ADRs |
| `reports/` | Trading knowledge base and backtest reports. Its links to `research_notes/` (raw notes) work only on the author's PC |
