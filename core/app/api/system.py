"""System check, backup and restore for the running core (T25)."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app import backup, selftest
from app.journal import AuditType
from app.version import VERSION, build_info

if TYPE_CHECKING:
    from .server import CoreServices

log = logging.getLogger("app.run")
HOLD = "system_check"
_running = asyncio.Lock()


def view(core: CoreServices) -> dict[str, Any]:
    home = core.home
    crashes = sorted((home / "crashes").glob("crash-*.txt")) if home else []
    return {"version": VERSION, "data_folder": str(home) if home else None, "check": core.check,
            "orders_held": list(core.engine.holds.values()), "restore_waiting": bool(home and (home / backup.PENDING).exists()),
            "crash_reports": len(crashes), "crash_folder": str(home / "crashes") if crashes and home else None}  # fmt: skip


async def check(core: CoreServices) -> dict[str, Any]:
    async with _running:  # one at a time
        calendar = core.plans.calendar if core.plans is not None else None
        report = await selftest.run_all(core.engine.live, core.source, calendar)
    core.check = report.view()
    core.audit.append(AuditType.SETTING_CHANGED, "system_check",
                      {"ok": report.ok, "failed": [s.id for s in report.stages if s.status == "fail"]})  # fmt: skip
    if report.ok:
        core.engine.holds.pop(HOLD, None)
    return core.check


async def save_backup(home: Path) -> dict[str, Any]:
    path = await asyncio.to_thread(backup.save, home)
    return {"file": str(path), "bytes": path.stat().st_size}


async def park_restore(home: Path, content: str) -> dict[str, Any]:
    try:
        blob = base64.b64decode(content, validate=True)
    except binascii.Error as e:
        raise backup.BackupError("The file did not arrive complete. Try again.") from e
    return await asyncio.to_thread(backup.park, home, blob)


# ---------------------------------------------------------------- after an update


def _this_build() -> dict[str, Any]:
    return {"version": VERSION, "code": build_info().get("code")}


def before_start(home: Path) -> bool:
    """Runs before any database is opened. Applies a waiting restore; if this is another build than last time, saves
    a backup first. True when the system check has to pass before orders may go to a connected account."""
    mark = home / "build.json"
    try:
        last = json.loads(mark.read_text(encoding="utf-8")) if mark.exists() else None
    except ValueError:
        last = {}
    changed = last != _this_build()
    if changed and last is not None:
        log.warning("updated to %s: saved %s", VERSION, backup.save(home, "before-update"))
    if backup.apply_pending(home):
        log.warning("a backup was restored; the bot is in Paper mode")
        changed = True
    return changed


async def check_after_update(core: CoreServices, home: Path) -> None:
    """The check runs by itself. The build is only marked as good once it passes, so a failure is checked again at
    the next start and orders stay held back until then."""
    result = await check(core)
    if result["ok"]:
        (home / "build.json").write_text(json.dumps(_this_build()), encoding="utf-8")
    else:
        core.engine.holds[HOLD] = "The system check after the update failed"
        core.bus.publish("alert", {"event": "system_check_failed"})
