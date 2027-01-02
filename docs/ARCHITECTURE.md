# Architecture — Multi-Platform Trading Assistant

> Working name: **the app**. A personal trading assistant that each trader installs on their own machine,
> connects to their own broker/exchange accounts, and grants explicit permissions to.
> Knowledge base: [`reports/Trading bot knowledge base.md`](../reports/Trading%20bot%20knowledge%20base.md)
> Build tasks: [`docs/tasks/`](tasks/00-README.md)

---

## 0. Scope of version 1: personal use (decided 2026-12-09)

Version 1 is built for **one user, on their own computer, with their own accounts**. Sharing with other traders comes later. Until then the following are **deferred**: licensing, legal review for serving others, and signed installers with automatic updates for other people. The browser extension (T24), other platforms (T04, T06) and copy trading (T18, T19) were deferred at first and have since been built; each task file says what is still unchecked.

**In scope for v1:**
- **MT5 brokers** (HFM, Exness, …): forex, **gold/silver**, indices, oil.
- **Crypto exchanges via ccxt**: **USDT-quoted** pairs such as BTC/USDT and ETH/USDT, plus USDT/fiat where the exchange lists it.
- **Paper trading.**
- The **Trade Planner** flow (§2b).
- A **compact companion panel** that sits beside the trading platform (§2c).
- **Learn mode** for beginners (T30).

The architecture below stays multi-platform, so widening the scope later means adding adapters, not redesigning.

---

## 1. Product principles (non-negotiable)

1. **Local-first, user-owned.** Everything runs on the user's device (or their own VPS). API keys never
   leave the device. No central server holds money, keys or trade decisions.
2. **Trade-only access, never withdraw.** The app refuses keys that have withdrawal permission where the
   platform exposes that flag.
3. **Risk manager has the final word.** No strategy, copy signal or user click bypasses the risk gate.
4. **Evidence over folklore.** A strategy can only trade live after it passes the validation lab
   (out-of-sample, costs included, beats a random-entry baseline). See knowledge base §Evidence.
5. **Honest probabilities, never promises.** The UI shows ranges and odds from simulations, never "guaranteed".
6. **Simple for beginners, deep for experts.** Default screens use plain language; advanced panels are opt-in.
7. **Progressive autonomy.** Paper → Suggest → Approve-each-trade → Auto-within-limits. Each level is unlocked
   deliberately by the user.

---

## 2. System overview

```
┌───────────────────────────────── User's computer / VPS ─────────────────────────────────┐
│                                                                                         │
│  ┌──────────────────────┐   ┌──────────────────────┐                                    │
│  │ Desktop App (Tauri)  │   │ Browser Extension    │   UI layer (TypeScript/React)      │
│  │ dashboards, planner, │   │ overlay on TradingView│                                   │
│  │ approvals, settings  │   │ / web terminals       │                                   │
│  └──────────┬───────────┘   └──────────┬───────────┘                                    │
│             │  HTTPS-less localhost REST + WebSocket (token-authenticated)               │
│  ┌──────────▼──────────────────────────▼───────────────────────────────────────────┐    │
│  │                         CORE ENGINE (Python 3.12 sidecar)                        │    │
│  │                                                                                  │    │
│  │  Local API ─► Orchestrator / Scheduler ─► Event Bus (in-process, async)          │    │
│  │                                                                                  │    │
│  │  ┌────────────┐ ┌────────────┐ ┌────────────┐ ┌────────────┐ ┌────────────────┐  │    │
│  │  │ Market Data│►│ Analysis   │►│ Strategy   │►│ Risk       │►│ Execution      │  │    │
│  │  │ Service    │ │ Engine     │ │ Engine     │ │ Manager    │ │ Engine         │  │    │
│  │  │ bars,specs,│ │ indicators,│ │ signals,   │ │ final gate,│ │ order state    │  │    │
│  │  │ sessions,  │ │ structure, │ │ ensemble,  │ │ limits,    │ │ machine,       │  │    │
│  │  │ calendar   │ │ regime,MTF │ │ rationale  │ │ kill switch│ │ reconciliation │  │    │
│  │  └─────▲──────┘ └────────────┘ └─────▲──────┘ └────────────┘ └───────┬────────┘  │    │
│  │        │                             │                                │           │    │
│  │  ┌─────┴──────────┐  ┌───────────────┴───┐  ┌────────────────┐        │           │    │
│  │  │ Backtest &     │  │ Copy-Trading      │  │ Monte Carlo     │        │           │    │
│  │  │ Validation Lab │  │ Analytics+Copier  │  │ Goal Planner    │        │           │    │
│  │  └────────────────┘  └───────────────────┘  └────────────────┘        │           │    │
│  │                                                                        │           │    │
│  │  Journal & Audit Log · Notifications · Secrets Vault (OS keychain)     │           │    │
│  │  Storage: SQLite (state, journal) + Parquet/DuckDB (price history)     │           │    │
│  │                                                                        │           │    │
│  │  ┌─────────────────────── Connector Layer (plug-ins) ──────────────────▼────────┐  │    │
│  │  │ MT5 │ MT4 bridge │ CCXT (100+ crypto) │ cTrader │ Deriv │ Alpaca/IBKR │ Paper │ Manual │ │
│  │  └──┬──────┬────────────┬────────────────────┬────────┬───────────┬─────────────┘  │    │
│  └─────┼──────┼────────────┼────────────────────┼────────┼───────────┼────────────────┘    │
│        │      │            │                    │        │           │                     │
│   MT5 terminal  MT4 terminal + EA                │        │           │                     │
└────────┼──────┼────────────┼────────────────────┼────────┼───────────┼─────────────────────┘
         ▼      ▼            ▼                    ▼        ▼           ▼
     HFM / Exness / XM …   Binance/Bybit/OKX…   cTrader brokers  Deriv  Stock brokers
```

### Data flow of one decision

1. **Market Data** receives a closed bar (or tick) from a connector, normalises it, stores it.
2. **Analysis Engine** updates indicators, structure (swings, S/R, BOS/CHoCH, FVG), regime and
   multi-timeframe context — using **only closed bars** (no lookahead).
3. **Strategy Engine** runs every enabled, *approved* strategy for that symbol; each returns zero or more
   `Signal`s (direction, entry, stop, targets, confidence, plain-language rationale).
4. **Risk Manager** sizes the position (stop-distance based), checks every limit (daily loss, exposure,
   correlation heat, news window, spread, cooldown), and either rejects with a reason or returns an
   `OrderIntent`.
5. **Execution Engine** acts according to the user's permission mode:
   - *Suggest* → notification + trade ticket only.
   - *Approve* → waits for one-click approval (with expiry).
   - *Auto* → sends the order immediately.
6. The connector places the order; the execution engine reconciles fills with broker state and writes the
   **journal** and **audit log**.

---

## 2b. The core user flow: Trade Planner (T28)

```
 ① You enter           ② The bot fills in          ③ The bot simulates         ④ You decide
 ─────────────         ──────────────────          ───────────────────         ─────────────
 Market: XAUUSD        Direction: BUY (why…)       10,000 price paths over     [Place trade]
 Capital: $500         Entry 2,412.30              your time limit, with       [Paper-trade it]
 Profit wanted: $25    Stop 2,404.10 (structure)   costs and news risk:        [Adjust & re-simulate]
 Time limit: 8 h       Target 2,420.50             • Target first   46%        [Cancel]
 (Direction: auto)     Size 0.03 lots              • Stop first     41%
                       Risk $24.60 (4.9%… ⚠)       • Neither by 8 h 13%
                       Margin $72                  Expected result −$0.90
                                                   VERDICT: ⚠ Caution — and why
```

**Steps:**
1. The user enters the market, the capital for the trade, the profit wanted and the time limit. Direction is optional: without one the planner takes the best strategy setup right now and names it, or says there is no good trade.
2. The planner uses live broker data (price, spread, contract spec, volatility forecast, news calendar, current analysis and signals) to **fill in direction, entry, stop, target, lot size and margin**. The plan must stay inside the risk manager's limits.
3. It runs a **Monte Carlo simulation** of price paths over the time limit and adds the base rate of similar historical setups.
4. It returns odds, the expected result after costs, and a **verdict**:
   - **Go**: encourage;
   - **Caution**;
   - **Warn**: discourage;
   - **Blocked**: breaks a risk rule.

   Every verdict comes with plain-language reasons and "what would improve it" suggestions, e.g. "Extend the time limit to 24 h → 58%", "Lower the target to $15 → 55%".
5. The user can:
   - **simulate again** with new values;
   - **paper-trade it**, as a forward test on live prices;
   - **place the real trade**, which needs a confirmation that repeats the risk in money terms;
   - **cancel**.
6. Every plan, simulation and decision is saved in the journal, so the user can see later how the bot's odds compared with reality. **Learn mode** explains each step.

**Honesty rule:** if no validated strategy gives an edge on that market right now, the planner says so. Without an edge, the chance of reaching the target before the stop is roughly stop ÷ (stop + target), minus costs. The planner shows this so the user learns why big targets with small stops rarely work.

## 2c. Form factor: a compact companion, not a full-screen app (T29)

- **Companion panel (default):** a narrow Tauri window, **~380 px wide**, that docks to the left or right edge of the screen next to MT5 or the exchange. Options:
  - always-on-top toggle;
  - adjustable opacity;
  - collapses to a **56-px mini bar** showing status, next event and open-trade P&L;
  - expands to the full dashboard only when the user asks.
- **On-chart overlay inside MT5:** a small MQL5 indicator (`bridges/mt5/CompanionOverlay.mq5`) draws the planned entry, stop and target lines, the key S/R zones and the "next news" marker **on the user's own MT5 chart**. It reads a JSON file that the core writes to MT5's `Common\Files` folder. The user keeps the platform's full chart, and the bot's plan is drawn on it. Its panel explains the chart and has buttons that ask the core to plan a trade and to place that plan; the core places it after its risk checks, never on a real-money account.
- **Permissions** (§6) say what the companion may do: read data, analyse, suggest, place with confirmation, or trade automatically within limits.

---

## 3. Components

| # | Component | Responsibility | Key tech |
|---|-----------|---------------|----------|
| 1 | **Connector layer** | One `BrokerConnector` interface; adapters per platform; symbol & contract-spec discovery | `MetaTrader5` pkg, MQL4 EA + shared files, `ccxt`, cTrader Open API, Deriv WS API, Alpaca REST API |
| 2 | **Market Data Service** | History download & cache, live bars, resampling without lookahead, sessions/DST, symbol registry | pandas/polars, Parquet, DuckDB, `zoneinfo` |
| 3 | **Economic calendar** | High-impact events, no-trade windows | paid API (Finnhub / Trading Economics) with pluggable source |
| 4 | **Analysis Engine** | Indicators (Wilder-correct), structure, patterns, regime, MTF context | numpy, numba, pandas |
| 5 | **Strategy Engine** | Strategy plug-ins, ensemble scoring, rationale text | Python plug-in registry |
| 6 | **Backtest & Validation Lab** | Event-driven backtests with real costs; walk-forward; Deflated Sharpe; PBO; random baselines; approval gate | numpy/numba, own engine (+ vectorised fast path) |
| 7 | **Monte Carlo Goal Planner** | User goal → sizing → probabilities, percentiles, feasibility | numpy (block bootstrap), closed-form barrier checks |
| 8 | **Risk Manager** | Final gate, guardrails, kill switch | pure Python, heavily unit-tested |
| 9 | **Execution Engine** | Order state machine, permission modes, idempotency, reconciliation | asyncio |
| 10 | **Copy-Trading** | Trader ingestion, metrics, danger detectors, scoring, copier | numpy/scipy |
| 11 | **Journal / Audit / Notifications** | Every decision logged with reason; desktop/Telegram/email alerts | SQLite, `apprise` |
| 12 | **Local API** | REST + WebSocket for UI/extension; token auth; localhost only | FastAPI, uvicorn |
| 13 | **Desktop App** | Beginner-friendly stylish UI | Tauri 2, React, TypeScript, Tailwind, shadcn/ui, TradingView Lightweight Charts |
| 14 | **Browser Extension** | Overlay analysis on TradingView/web terminals; quick tickets | TypeScript, Manifest V3, React |
| 15 | **Packaging** | Windows installer (MSI), signed updates, VPS headless mode | Tauri bundler, PyInstaller/Nuitka, Docker (VPS) |

---

## 4. Programming languages — recommendation

| Layer | Language | Why |
|-------|----------|-----|
| **Core engine** | **Python 3.12+** | The only language with *official* MT5 bindings (`MetaTrader5`), the best crypto library (`ccxt`), and the strongest quant/ML stack (numpy, pandas, polars, numba, scikit-learn, LightGBM, statsmodels, hmmlearn). Speed-critical loops use **numba** (compiles to native code). |
| **MT4 bridge (and optional MT5 EA)** | **MQL4 / MQL5** | MT4 has no external API; a small Expert Advisor running inside the terminal is the only reliable way in. |
| **Desktop UI** | **TypeScript + React** in **Tauri 2** (Rust shell) | Modern, stylish UI with a huge component ecosystem; Tauri installers are ~10× smaller and lighter than Electron; Rust shell manages the Python sidecar and OS keychain. |
| **Browser extension** | **TypeScript** (Manifest V3) | Required by browsers; shares UI components and API client with the desktop app. |
| **Charts** | TradingView **Lightweight Charts** (JS, Apache-2.0) | Professional-looking candlestick charts, tiny, free. |
| **Storage** | SQLite + Parquet/DuckDB | Zero-install local databases; Parquet is fast columnar storage for years of bars. |

**Why not one language?** A single-language app would have to give up either official broker access
(Python/MQL) or a modern, stylish UI (TypeScript). The split is clean: UI ↔ core talk only through the
local API, so each side can be built and tested independently.

**Rejected alternatives:** C#/.NET (good for cTrader but weak crypto/quant ecosystem), pure Electron
(heavy), Java (no MT5 bindings), Rust core (great speed, but the quant + broker ecosystem is immature).

---

## 5. Key interfaces (contracts between components)

```python
class BrokerConnector(Protocol):
    id: str                                   # "mt5", "ccxt:binance", ...
    capabilities: set[Capability]            # MARKET_DATA, TRADING, HISTORY, STREAMING, HEDGING, ...
    async def connect(self, creds: CredentialRef) -> None
    async def list_symbols(self) -> list[SymbolSpec]          # contract size, digits, tick size/value, min/max/step lot, sessions, swap
    async def get_bars(self, symbol, timeframe, start, end) -> BarFrame   # closed bars only, UTC
    async def stream(self, symbols, on_tick, on_bar) -> Subscription
    async def account(self) -> AccountState                    # balance, equity, margin, currency, leverage
    async def positions(self) -> list[Position]
    async def orders(self) -> list[Order]
    async def place(self, intent: OrderIntent) -> OrderAck     # idempotent via client_order_id
    async def modify(self, order_or_pos_id, sl=None, tp=None) -> OrderAck
    async def close(self, position_id, volume=None) -> OrderAck
    async def history(self, start, end) -> list[Deal]
```

```python
@dataclass
class Signal:
    strategy_id: str; symbol: str; timeframe: str; side: Side
    entry: Price | Literal["market"]; stop: Price; targets: list[Price]
    p_win: ProbEstimate        # calibrated P(target before stop): point, low, high, n, method (T27)
    expires_at: datetime
    rationale: list[str]       # plain-language bullet points shown to the user
    evidence_grade: Literal["strong", "moderate", "experimental"]
```

```python
@dataclass
class UserGoal:
    capital: Money; target_return: float; horizon_days: int
    max_loss: float            # e.g. 0.10 = never lose more than 10% of capital
    objective: Literal["max_profit", "best_balance", "hit_target", "safest"]
    markets: list[str]; autonomy: Literal["paper", "suggest", "approve", "auto"]
```

All money values use `Decimal`; all timestamps are timezone-aware UTC; all prices are rounded to the
symbol's tick size at the connector boundary.

---

## 6. Permission model (what a user grants)

| Permission | Default | Effect |
|-----------|---------|--------|
| Read market data | On | Prices, history, specs |
| Read account | Off until connected | Balance, positions, history |
| Suggest trades | On | Notifications and trade tickets |
| Trade with approval | Off | Each order needs a click; approval expires after N seconds |
| Trade automatically | Off; locked until 30 days paper or explicit override | Only within user limits |
| Copy traders | Off | Copier can open trades inside copy-allocation limits |
| Withdraw | **Never available** | App rejects keys with withdrawal rights |

Permissions are stored per connected account and shown on one plain-language screen. Every change is
written to the audit log and takes effect after a confirmation; **risk increases take effect after a
24-hour delay** (anti-tilt guardrail from the knowledge base).

---

## 7. Security model

- Secrets in the **OS keychain** (Windows Credential Manager / macOS Keychain) via Tauri + Python `keyring`; never in config files or logs.
- Local API binds to `127.0.0.1` only, a port from a small fixed range (47811 to 47815, so that the paired extension finds it), per-session bearer token handed to the UI by Tauri; browser extension pairs once via a code shown in the desktop app.
- Signed auto-updates; reproducible builds; no telemetry unless the user opts in.
- Secrets redaction in logs; crash reports scrubbed.
- MT4/MT5 investor (read-only) passwords for copy-trading analysis are stored the same way and can be revoked from the UI.

---

## 8. Storage layout

```
%APPDATA%/TradingApp/
  config.toml            # non-secret settings
  state.db               # SQLite: accounts, permissions, strategies, signals, orders, journal, audit
  data/bars/{source}/{symbol}/{timeframe}/year=YYYY.parquet
  data/calendar/*.parquet
  logs/*.jsonl           # rotated, secrets redacted
```

---

## 9. Deployment modes

1. **Desktop (default):** Tauri app launches the Python core as a sidecar; closes to tray and keeps running.
2. **Headless VPS:** Same core in Docker / Windows service with MT5 terminal; desktop app connects remotely
   over an SSH tunnel or WireGuard — never an open port.
3. **Browser extension:** Always a *client* of 1 or 2, never a standalone trader.

---

## 10. Repository layout (monorepo)

```
/core                 Python engine (uv / pyproject)
  /app/connectors     mt5/, mt4/, ccxt/, ctrader/, deriv/, alpaca/, paper/, manual/
  /app/data           market data, sessions, calendar
  /app/analysis       indicators/, structure/, patterns/, regime/, mtf/
  /app/strategies     builtin strategy plug-ins
  /app/lab            backtester, validation
  /app/planner        monte carlo, goal planner
  /app/risk           risk manager, guardrails
  /app/execution      order state machine
  /app/copy           analytics, detectors, copier
  /app/journal        journal, audit, notifications
  /app/api            FastAPI app
  /tests
/bridges/mt4          MQL4 EA (TradeBridge)
/bridges/mt5          MQL5: CompanionOverlay indicator (draws plans on the MT5 chart), calendar exporter
/desktop              Tauri + React app
/desktop/extension    Browser extension
/packages/ui          shared React components + design tokens
/packages/api-client  generated TypeScript client from OpenAPI
/docs                 architecture, tasks, ADRs
/reports              knowledge base (/research_notes, the raw notes, is not published)
```

---

## 11. Build order (phases)

Re-ordered on 2026-12-09 for **personal use**, so the user's main flow (plan → simulate → decide) works on paper as early as possible:

| Phase | Tasks | Outcome |
|-------|-------|---------|
| **0. Foundation** | T00–T02 | Repo, domain model, paper broker |
| **1. See the market** | T03, T05, T07, T09, T08 (part A) | Live MT5 and crypto data, indicators, news calendar |
| **2. First usable app** | T16, T28, T17, T20, T21, T29, T23 (light) | Trade Planner with simulation in the compact panel; paper and confirm-to-trade |
| **3. Intelligence** | T10, T11, T12, T13, T14, T27, T15 | Analysis, validated strategies, calibrated odds, goal planner |
| **4. Learn & polish** | T30, T22 (full dashboard), T08 (parts B–E) | Learn mode, full dashboard, news intelligence |
| **5. Later (wider scope)** | T04, T06, T24, T18, T19, T25 | MT4/other platforms, browser extension, copy trading, installers for sharing |
| **Always** | T26 | Tests and go-live checklist run throughout |

See [`docs/tasks/00-README.md`](tasks/00-README.md) for dependencies and details.
