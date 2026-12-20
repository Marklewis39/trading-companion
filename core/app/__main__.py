"""The trading core's command line: ``python -m app …`` from source, ``app-core.exe …`` when installed (T25).

app-core                       what the desktop window starts
app-core --headless            for a server (VPS): fixed port, keeps its access link, reconnects to MetaTrader 5
app-core --selftest            check that everything works; exit code 1 if something does not
app-core --backup              write a backup zip to the data folder and print where
app-core --restore FILE        check a backup and put it back at the next start
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import logging.handlers
import os
import sys
from pathlib import Path

from app.version import VERSION, frozen

HEADLESS_PORT = 8765


def _prepare_frozen(data_dir: Path) -> None:
    """Compiled indicators are cached between starts; the installed program folder may not be writable."""
    if frozen():
        os.environ.setdefault("NUMBA_CACHE_DIR", str(data_dir / "cache" / "numba"))


def _utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _headless_log(data_dir: Path) -> None:
    folder = data_dir / "logs"
    folder.mkdir(exist_ok=True)
    h = logging.handlers.RotatingFileHandler(
        folder / "core.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.getLogger().addHandler(h)
    for name in ("app.run", "app.headless"):
        logging.getLogger(name).setLevel(logging.INFO)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="app-core", description="Trading Companion core")
    ap.add_argument("--version", action="version", version=VERSION)
    ap.add_argument(
        "--port", type=int, default=0, help=f"0 = any free port ({HEADLESS_PORT} with --headless)"
    )
    ap.add_argument("--ui-origin", default=None, help="extra allowed origin, e.g. the Vite dev server")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--headless", action="store_true", help="run without the desktop window (server)")
    mode.add_argument("--selftest", action="store_true", help="check that the system works, then exit")
    mode.add_argument("--backup", action="store_true", help="save a backup, then exit")
    mode.add_argument("--restore", metavar="FILE", help="restore a backup at the next start")
    a = ap.parse_args(argv)

    from app.config import default_data_dir

    _utf8()
    data_dir = default_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    _prepare_frozen(data_dir)  # before anything imports numba

    if a.selftest:
        from app import selftest

        report = selftest.run()
        print(report.text())
        return 0 if report.ok else 1
    if a.backup or a.restore:
        from app import backup

        try:
            if a.backup:
                print(backup.save(data_dir))
            else:
                backup.park(data_dir, Path(a.restore).read_bytes())
                print("The backup is complete. It is put back the next time the app starts.")
        except (backup.BackupError, OSError) as e:
            print(e, file=sys.stderr)
            return 1
        return 0

    from app import crash, single

    crash.install(data_dir / "crashes")
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    try:
        single.take(data_dir)
    except single.AlreadyRunning as e:
        print(json.dumps({"event": "error", "message": str(e)}), flush=True)
        return 3

    from app.api import run

    if a.headless:
        _headless_log(data_dir)
    try:
        asyncio.run(
            run.main(a.port or (HEADLESS_PORT if a.headless else 0), a.ui_origin, headless=a.headless)
        )
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
