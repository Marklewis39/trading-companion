# T00 — Project setup, tooling & CI

**Phase:** 0 · **Depends on:** — · **Effort:** 1–2 days

## Goal
A monorepo where the Python core, the MQL bridges, the Tauri desktop app, the browser extension and the
shared UI packages build, lint and test with one command each, locally and in CI.

## Why
Every later task assumes consistent tooling. Strict typing and tests from day one are cheap insurance in
software that moves money.

## Scope
**In:** repo layout, package managers, linters, formatters, type checkers, test runners, pre-commit,
GitHub Actions CI, ADR (architecture decision record) folder, `.gitignore`, licence decision.
**Out:** any trading logic.

## Steps
1. Create the layout from `ARCHITECTURE.md §10` (`core/`, `bridges/`, `desktop/`, `extension/`, `packages/`, `docs/`).
2. **Python core**
   - `uv init core`; Python 3.12; dependencies grouped: `base`, `mt5` (Windows-only marker), `crypto`, `ml`, `dev`.
   - Tools: `ruff` (lint + format), `mypy --strict`, `pytest`, `pytest-asyncio`, `hypothesis`, `pytest-cov`.
   - `core/app/__init__.py`, `core/app/settings.py` (pydantic-settings), `core/tests/test_smoke.py`.
3. **JS workspace**
   - `pnpm` workspaces: `desktop`, `extension`, `packages/ui`, `packages/api-client`.
   - TypeScript strict, ESLint, Prettier, Vitest.
4. **Pre-commit**: ruff, mypy, prettier, eslint, `detect-secrets` (blocks committed keys).
5. **CI (GitHub Actions)**: matrix `windows-latest` + `ubuntu-latest`; jobs: `core-lint`, `core-test`,
   `js-lint`, `js-test`. MT5 tests are marked `@pytest.mark.mt5` and skipped in CI (need a terminal).
6. `docs/adr/0001-language-choice.md` recording the decisions in ARCHITECTURE §4.
7. `.gitignore`: `.env`, `*.db`, `data/`, `logs/`, `node_modules/`, `target/`, `.venv/`, `*.ex4`, `*.ex5`.
8. `Makefile` or `justfile` with: `setup`, `lint`, `test`, `dev`, `build`.

## Acceptance criteria
- [ ] `just setup && just lint && just test` succeeds on a clean Windows machine.
- [ ] CI is green on both OSes.
- [ ] Committing a fake API key is blocked by pre-commit.
- [ ] ADR 0001 exists.

## Tests
- Smoke test imports `app` and reads default settings.

## Pitfalls
- `MetaTrader5` is Windows-only; guard imports so Linux CI still runs.
- Don't put the repo's `data/` inside OneDrive sync if possible (huge Parquet churn) — make the data dir configurable.

## References
- ARCHITECTURE.md §4, §10
