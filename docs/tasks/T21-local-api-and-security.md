# T21 — Local API server & security

**Phase:** 4 · **Depends on:** T17, T20 · **Effort:** 4–5 days

## Goal
A secure local REST + WebSocket API that is the *only* way the desktop app and the browser extension talk to
the core, plus the secrets vault.

## Specifications
- **FastAPI + uvicorn**, bound to `127.0.0.1` on a port from a small fixed range (47811 to 47815, so the paired extension finds it); port + one-time bearer token handed to the Tauri shell
  via the sidecar's stdout handshake. Every request requires the token; CORS denies all origins except the app and the paired extension id.
- **Browser-extension pairing**: desktop shows a 6-digit code; extension submits it → receives a scoped token (read + approve, never settings/permissions/keys).
- **Endpoints (versioned `/v1`)**: `accounts`, `symbols`, `bars`, `analysis/{symbol}`, `signals`, `approvals/{id}:approve|reject`,
  `orders`, `positions`, `planner/run`, `backtests`, `strategies`, `copy/traders`, `journal`, `settings`, `permissions`, `killswitch`, `health`.
- **WebSocket** `/v1/stream`: ticks (throttled), bar closes, signals, approval requests, order updates, alerts.
- **OpenAPI** schema → generated TypeScript client in `packages/api-client`.
- **Secrets vault**: Python `keyring` (Windows Credential Manager / macOS Keychain); keys referenced by `CredentialRef` ids; never
  returned by any endpoint once stored (write-only).
- **Hardening**: request size limits, rate limiting on approve/kill endpoints, structured errors, log redaction middleware, dependency
  pinning + `pip-audit` in CI.

## Acceptance criteria
- [ ] Request without token → 401; extension token cannot change settings → 403 (tests).
- [ ] API never returns a stored secret (test).
- [ ] TS client regenerates from OpenAPI in CI and the build fails on drift.
- [ ] `pip-audit` and `pnpm audit` clean.

## Pitfalls
- Don't bind to `0.0.0.0` — a malicious device on the same Wi-Fi could trade the account.
- Websites can attack `localhost` APIs (DNS rebinding/CSRF): validate `Host` header and require the token on every call.

## References
- ARCHITECTURE §7.

## Status (v1 build)
Code: `core/app/api/` (install with the `api` extra: FastAPI, uvicorn, keyring)
- `server.py`: `create_app(core, auth, hosts=…)` and `serve(core)`. Binds 127.0.0.1 on a random free port and
  prints one JSON line `{"event":"ready","port":…,"token":…}` for the desktop shell. `Guard` ASGI layer checks `Host`
  (DNS rebinding), refuses foreign `Origin`s (CSRF; WebSockets too), caps bodies at 64 KiB and refuses chunked
  uploads, answers CORS only for the app and paired extensions. Structured errors `{"error": {code, message}}`.
  Request log has method, path, status and caller name only; uvicorn access log off.
  Endpoints `/v1`: health, accounts, symbols, bars, positions, orders (GET + POST), signals, approvals,
  `approvals/{id}:approve|reject` (rate-limited), planner/run (503 until the T29 glue sets `plan_runner`), journal (+
  weekly review), settings, permissions, credentials, killswitch (rate-limited), pairing. analysis, backtests,
  strategies, copy/traders answer 501 until their tasks land. WebSocket `/v1/stream`: token in the first message
  (never in the URL), order updates / approval requests / signals / alerts from the engine, ticks throttled to 4/s.
- `auth.py`: app token (all scopes), extension pairing (6-digit code, 2 minutes, 5 tries, single use) → token with
  read + approve only; token hashes only, constant-time compare; sliding-window rate limiter.
- `vault.py`: secrets in Windows Credential Manager via `keyring`; the app stores a `CredentialRef` (id, kind, label,
  last 4 characters). Storing is write-only; each stored value is also registered with the audit log's redactor.
- `events.py`: event bus (slow clients drop their oldest messages; the engine is never blocked).
- `openapi.py`: writes `core/openapi.json`; a test fails when the file is out of date (drift check).

- [x] No token → 401; extension token → 403 on settings, permissions, keys, orders, kill switch, pairing.
- [x] API never returns a stored secret (every GET endpoint scanned, plus the database file).
- [~] OpenAPI drift check runs in the test suite; TypeScript client generation comes with the desktop app (T29).
- [~] `pip-audit` (2026-12-13): only finding is orjson 3.13.0 (4 advisories, no fixed version yet), pulled in by
      ccxt; re-check when a fix ships. `pnpm audit` comes with the desktop app.
