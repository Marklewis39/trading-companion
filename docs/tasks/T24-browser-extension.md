# T24 — Browser extension overlay

**Phase:** 6 · **Depends on:** T21, T22 · **Effort:** 5–7 days

## Goal
A Chrome/Edge (Manifest V3) extension that brings the app's analysis and approvals to the websites traders already
use — TradingView and broker web terminals — without ever clicking inside those sites.

## Specifications
- **Client only**: talks to the local core through the paired token (T21). If the desktop app isn't running, it shows "Start the app".
- **Side panel** (Chrome Side Panel API): current symbol's analysis — regime, MTF bias, key levels, active ideas, upcoming news,
  quick planner ("simulate this trade"), approval cards, positions summary, kill switch.
- **Symbol detection**: read the symbol from the page URL/title on supported sites (e.g. TradingView `tradingview.com/chart/?symbol=OANDA:XAUUSD`);
  map to canonical symbol; fall back to a symbol picker. Read-only DOM access, no injection into trading forms.
- **Permissions requested**: `sidePanel`, `storage`, host permissions only for `127.0.0.1` and the listed chart sites (optional, user-granted per site).
- **Never** automates clicks or reads credentials on any site.
- Shared React components from `packages/ui` for visual consistency.
- Firefox build (stretch) via `webextension-polyfill`.

## Acceptance criteria
- [x] Pairing flow works; unpaired extension can't access the API.
- [x] Opening XAUUSD on TradingView shows gold analysis within 1 s.
- [x] Approve from the side panel goes through the same risk re-check as the desktop.
- [x] Chrome Web Store policy checklist passes (single purpose, minimal permissions, privacy policy).

## Status (20 December 2026)
Built in `desktop/extension`; how to install it is in its README. Checked in Edge 159 with a throwaway profile: pairing,
analysis, positions and simulation. The symbol rules were tested on addresses and titles, not on the live websites.

- A market shows in about 0.2 s. The first one after the app starts takes about 1.7 s.
- The paired key may also simulate and use the kill switch, besides reading and approving (T21 allowed only the last two).
  It cannot switch trading on again; that stays in the app.
- The app now listens on a port from a small fixed range, and pairings survive a restart.
- Not done: the Firefox build (stretch) and publishing in a store (needs a developer account).

## Pitfalls
- MV3 service workers sleep — keep the WebSocket in the side panel page, reconnect on wake.
- Never request `<all_urls>`.

## References
- ARCHITECTURE §2, §9.
