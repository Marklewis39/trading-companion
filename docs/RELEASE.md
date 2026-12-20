# Release checklist

Copy this list into the notes of each release and tick every line. A line that cannot be ticked is written down
with the reason; it is never ticked "because it worked last time".

## 1. Code
- [ ] `scripts\check.ps1` passes on a clean checkout, and the `checks` workflow is green on `main`.
- [ ] Coverage of `risk/`, `execution/` and `domain/` together is at least 85% (last measured: 93%, 20 December 2026).
- [ ] `python -m app.api.openapi --check` reports no drift.
- [ ] Dependency audits are clean (`pip-audit`, `npm audit --omit=dev`), apart from the exceptions below.
- [ ] No secret, account number, e-mail address or personal file is in the commit.

### Accepted audit exceptions
| Package | Advisories | Why it is accepted | Remove when |
|---|---|---|---|
| orjson 3.13.0 (installed by ccxt) | PYSEC-2026-4403, -4404, -4405, -4406 | No fixed version exists. The app does not import it itself; ccxt uses it to read answers from the exchanges the user chose. | A fixed version is published |

## 2. Connectors (demo, testnet or paper accounts only)
- [ ] MetaTrader 5: the terminal shows a **demo** account, then `pytest tests/connectors --run-mt5`.
- [ ] Crypto: `pytest tests/connectors --run-network` with testnet keys.
- [ ] Settings > Before real money > "Test this broker" passes on each broker's demo account.
- [ ] Kill the core while a demo trade is open: the platform still holds the stop, and after a restart the trade is
      recognised and not sent again.

## 3. Installer
- [ ] `scripts\build.ps1` finishes, and the version is the new one in the app's System card.
- [ ] Installing over the previous version keeps settings, journal and credentials.
- [ ] On a PC without Python: install, start, practice trade, backup, uninstall.
- [ ] The first-start warning of Windows is described in the README for as long as the installer is not signed.

## 4. Words
- [ ] New numbers on screen have a glossary entry.
- [ ] No text promises a profit. Predictions show their odds and their range.

## Going live (per account and strategy)
The app checks lines 1 to 6 itself (Settings > Before real money). With real money, Auto stays locked until all six
are done, and the typed phrase does not unlock it.

1. [ ] The validation lab approved the strategy for this market, candle length and cost profile.
2. [ ] At least 30 days and 10 trades on paper, with results inside the range the backtest predicted.
3. [ ] The test on this broker's demo account passed.
4. [ ] The user read the risk limits, and the daily loss lock works with them.
5. [ ] The kill switch closed trades on a demo account.
6. [ ] A code sent to the user's phone came back.
7. [ ] The first 20 real trades risk at most 0.25% each (the app enforces this); larger limits start after 24 hours.
8. [ ] The weekly review arrives, and the monitor that sends strategies back to paper is running.
