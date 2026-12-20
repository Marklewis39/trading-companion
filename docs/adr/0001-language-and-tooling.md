# ADR 0001: Languages and tooling

**Status:** accepted · **Date:** 2026-12-09

## Decision
| Layer | Choice |
|---|---|
| Core engine | **Python ≥ 3.12** (developed on 3.13), pydantic v2 models, numpy (numba later for hot loops) |
| Broker access | `MetaTrader5` Python package (MT5), `ccxt` (crypto); MQL5 for code that must run inside MT5 (chart overlay, calendar export) |
| UI | **TypeScript + React in Tauri 2**: a compact companion panel (ARCHITECTURE §2c) |
| Storage | SQLite (state, journal), Parquet + DuckDB (price history) |
| Tooling | venv + pip (venv outside OneDrive), ruff, mypy `--strict`, pytest, pytest-asyncio, hypothesis |

## Reasons
- Python is the only language with official MT5 bindings, and it has the best crypto (ccxt) and quant/ML libraries.
- MQL5 is the only way to draw on the user's MT5 chart.
- Tauri gives a small, light window that suits a panel beside the platform. Electron is about 10× heavier.
- **pip/venv instead of uv for now:** this avoids installing an extra tool. It can switch to uv later without code changes.
- The virtual environment lives in `%LOCALAPPDATA%` because the project folder is inside OneDrive.

## Consequences
- Building the Tauri UI needs Rust (`rustup`) and pnpm. They are installed when phase 2 (T29) starts.
- MT5 tests are marked `@pytest.mark.mt5` and need a running terminal.
