# Browser extension (T24)

A side panel for Chrome and Edge that shows the app's analysis of the market on your chart. It uses the same
components as the companion panel (`../src`).

## Install
1. Build it with `npm run build:extension` in `desktop/`. With the installed app, use the folder `extension` inside the
   app's own folder instead.
2. Open `chrome://extensions` or `edge://extensions` and switch on **Developer mode**.
3. Press **Load unpacked** and choose `desktop/dist-extension` (or the folder `extension` from step 1).
4. Press the extension's button in the toolbar. The side panel opens and asks for a code.
5. In the app, open **Settings**, find **Browser extension** and press **Connect the browser**. Type the code.
6. Press **Follow my charts** if the panel may follow TradingView, Binance, Bybit and OKX. Without this you choose the
   market yourself.

## How it works
- The app listens on one of the ports 47811 to 47815 on `127.0.0.1`; the extension tries these five.
- The extension's id comes from the public `key` in `public/manifest.json`, so it is the same on every computer. The
  private half of that key was not kept: it is needed only for packing a `.crx` file, which nobody does here.
- The paired key can read, approve, simulate and stop (`EXTENSION_SCOPES` in `core/app/api/auth.py`).
- An approval goes through the same risk check in the core as an approval in the app.

## Store rules, checked on 20 December 2026
| Rule | How it is met |
|---|---|
| One purpose | Shows the app's analysis beside a chart |
| Smallest permissions | `sidePanel`, `storage`, `http://127.0.0.1/*`; the four chart sites are optional and asked for by a button |
| No remote code | Everything is in the package; the content security policy allows connections to `127.0.0.1` only |
| Privacy policy | [PRIVACY.md](PRIVACY.md) |
| No reading of, or acting on, websites | There is no content script and no `scripting` permission |

The extension is not in a store. Publishing it needs a developer account.
