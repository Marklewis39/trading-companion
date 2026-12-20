# Desktop companion panel (T29)

React + TypeScript + Vite. A narrow panel (360–440 px) with a 56-px mini bar; tabs Plan, Watch, Trades, Learn,
Settings. It talks only to the core's local API (T21).

## Try it without MT5 (demo core, paper money, made-up prices)

```powershell
cd core
& "$env:USERPROFILE\.trading-companion\venv\Scripts\python.exe" -m app.api.devserver
```

```powershell
cd desktop
npm install
npm run dev
```

Open the link the core prints (`http://localhost:5173/#token=…`). The token travels in the `#` part of the
link, which browsers never send to a server. Markets follow real hours, so gold and forex are closed at weekends;
the bitcoin CFD trades 24/7.

## The desktop window (Tauri 2)
Needs Rust (rustup) and the Visual Studio 2022 C++ Build Tools. Keep the build folder out of OneDrive:

```powershell
$env:CARGO_TARGET_DIR = "$env:USERPROFILE\.trading-companion\cargo-target"; npx tauri dev
```

The window starts the core itself (`--port 0`), reads `{"event":"ready","port":…,"token":…}` from its stdout and
passes port and token to the panel in memory; the token never appears in a URL or a file. The core's own messages go
to `core.log` in `%LOCALAPPDATA%\com.personal.tradingcompanion\logs`. It starts the real launcher, `python -m app`
(T23): MetaTrader 5 if setup chose it, otherwise practice prices. Set `TC_CORE_MODULE`, `TC_PYTHON` or `TC_CORE_DIR`
to override (e.g. `TC_CORE_MODULE=app.api.devserver` for the made-up-price demo).

Window behaviour: frameless, docked to the right edge by default (Settings → Window: left, right or floating,
remembered per monitor layout), always on top without taking keyboard focus, see-through 60–100 %, mini bar
380 × 56, `Ctrl+Alt+J` shows/hides it from anywhere, Windows notifications only when the panel is not in front.

## Checks
`npm test` (Vitest), `npx tsc -p tsconfig.json --noEmit`; both also run from `scripts\check.ps1`.
Rust: `cargo clippy` in `src-tauri` (clean).
