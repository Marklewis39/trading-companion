# T25 — Packaging, updates & VPS mode

**Phase:** 8 · **Depends on:** T22 · **Effort:** 4–6 days

## Goal
One-click installers other traders can download and install, safe automatic updates, and a headless mode that
keeps trading 24/7 on a cheap Windows VPS.

## Steps
1. **Core binary**: freeze the Python core with PyInstaller (or Nuitka for speed/obfuscation) as a Tauri sidecar per OS.
2. **Installers**: Tauri bundler → Windows MSI/NSIS (primary), macOS DMG (analysis + crypto; MT5 via VPS), Linux AppImage (stretch).
3. **Code signing**: Windows Authenticode certificate (avoids SmartScreen warnings), Apple notarisation.
4. **Auto-update**: Tauri updater with signed manifests; staged rollout; never update while positions are being modified
   (update waits for a quiet moment); release notes in plain language; rollback on failed health check.
5. **Headless/VPS mode**: `app-core --headless` as a Windows service (NSSM or native) next to the MT5 terminal; remote access from the desktop
   app over **SSH tunnel or WireGuard only**; Docker image for crypto-only Linux VPS.
6. **Licensing/distribution**: free personal licence + optional key system later; EULA with risk disclaimers and "not investment advice".
7. **Crash reporting**: opt-in, scrubbed of secrets and account numbers.
8. **Backup/restore**: export `state.db` + settings (not secrets) and re-import on a new machine.

## Additions from the Jarvis code review
9. **Built-in self-test** (`app-core --selftest` and a "Run system check" button): runs the full pipeline (data → strategy → risk → pre-send audit → paper broker → journal) on a bundled **synthetic** market for a few thousand bars, plus connector ping, clock/time-zone check and calendar freshness. Pass/fail is reported per stage. It runs automatically after every update, before live trading resumes. The result screen always says: *"This checks that the system works. It says nothing about whether a strategy makes money."*
10. **File-based emergency stop** (`STOP` / `STOP_ALL`, see T17) is documented for headless/VPS users. The service watches the file even while the UI is disconnected.

## Acceptance criteria
- [ ] Fresh Windows 11 VM: install → onboarding → paper trade without any developer tools.
- [ ] Update from vN to vN+1 preserves data and settings; signature tampering blocks the update.
- [ ] VPS mode survives reboot and reconnects MT5 automatically.
- [x] Installer size < 150 MB (126 MB).

## Status (2026-12-20)
Built with `scripts/build.ps1`: PyInstaller packs the core into one folder (`core/packaging/`), Tauri adds it to the
window as a resource and makes one NSIS setup file for the current user. The packed core must pass its own check first.

- **Tried on the development PC, with no developer tools on the path:** silent install to an empty folder, window starts
  its own core, first setup step, a paper trade, reinstall over the top with the data unchanged, uninstall without
  leftovers (the data folder stays). Not tried: a clean Windows 11 PC.
- **System check** (`app/selftest.py`): market data, strategy and simulator, risk limits, pre-send audit and practice
  broker, journal, STOP file, clock, connection, calendar. In Settings, as `app-core --selftest`, and by itself when the
  build differs from the last one. Until it passes, nothing is sent to a connected account (`ExecutionEngine.holds`).
- **Backup and restore** (`app/backup.py`): no keys, permissions or access link in the file. A restore happens at the
  next start, saves the old data first, returns to Paper mode and cannot loosen risk limits at once. A changed build also
  saves a backup before it opens the data.
- **Server mode** (`--headless`, `docs/VPS.md`): fixed local port, the panel served there for an SSH tunnel, a link that
  survives restarts, waits for and reconnects MetaTrader 5, refuses another account. Started by a scheduled task at
  sign-in, because a Windows service cannot reach the MetaTrader 5 window. Reconnecting is tested with a fake terminal
  only; a real reboot has not been tried.
- **One core per data folder** (`app/single.py`). **Crash reports** (`app/crash.py`) are local files, scrubbed, never sent.
- **Licence and risk notice:** `desktop/src-tauri/EULA.txt`, shown by the installer. Not checked by a lawyer.
- **Also fixed:** the MT5 connector now checks the account type before every order. Before, switching MetaTrader 5 from a
  demo to a real account while the app ran was not noticed.
- **Check for updates** (23 December 2026): a button in the System card asks GitHub whether a newer release is published
  and says where to get it. It installs nothing.
- **Not built:** automatic installing of updates (needs an update signing key that the owner keeps, and published releases),
  code signing (needs a bought certificate; until then Windows SmartScreen warns), the Docker image (the launcher has no
  crypto exchange source), macOS and Linux installers.

## Pitfalls
- Antivirus false positives on PyInstaller binaries — sign everything, submit to Microsoft for analysis.
- Distributing to others may carry legal duties in some countries — keep "software tool, user decides" framing and get local legal advice before charging.

## References
- ARCHITECTURE §9; earlier discussion on distribution and regulation.
