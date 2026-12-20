"""Backup and restore (T25): one zip with the journal, the practice accounts and the settings.

What is never in it: API keys and passwords (they live in the Windows Credential Manager, and the list that points to
them is removed), permissions (a restored app always starts in Paper mode) and caches that can be rebuilt.

Restoring is done in two steps because the databases are open while the app runs: the uploaded file is checked and
parked as ``restore.zip``, and the next start applies it before anything is opened. The files it replaces are first
saved to ``backups/before-restore-*.zip``. Risk limits never loosen through a backup: the limits in it go through the
same rule as a change in Settings (stricter at once, riskier after 24 hours), and today's loss counters stay.
"""

from __future__ import annotations

import io
import json
import logging
import re
import sqlite3
import zipfile
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from app.domain import RiskSettings
from app.risk import RiskLedger
from app.risk.ledger import LedgerState
from app.version import VERSION

log = logging.getLogger("app.backup")

FORMAT = 1
MANIFEST = "backup.json"
PENDING = "restore.zip"
MAX_FILE = 200_000_000  # unpacked, per file: a tiny zip cannot fill the disk
MAX_TOTAL = 400_000_000
# relative to the data folder; "practice/" is the same set for the made-up-price account
_DATABASES = ("state.db", "paper.sqlite", "manual.sqlite", "lab.db", "learn.db")
_FILES = ("config.toml", "strategy_status.json", "news_settings.json")
_FOLDERS = ("copy",)  # imported trader histories. Not "copying": a live copy must never restart by itself
LEDGER = "ledger.sqlite"


class BackupError(Exception):
    """With a plain-language message."""


def _allowed(name: str) -> bool:
    parts = PurePosixPath(name).parts
    if "\\" in name or ":" in name or ".." in parts or name.startswith("/"):
        return False
    if parts and parts[0] == "practice":
        parts = parts[1:]
    elif len(parts) > 2 and parts[0] == "platforms" and re.fullmatch(r"[a-z0-9-]{1,40}", parts[1]):
        parts = parts[2:]
    elif name == LEDGER:
        return True
    if len(parts) == 1:
        return parts[0] in _DATABASES or parts[0] in _FILES
    return len(parts) == 2 and parts[0] in _FOLDERS and parts[1].endswith(".json")


def _members(data_dir: Path) -> Iterator[tuple[str, Path]]:
    for prefix in (
        "",
        "practice/",
        *(f"platforms/{p.name}/" for p in sorted((data_dir / "platforms").glob("*"))),
    ):
        root = data_dir / prefix if prefix else data_dir
        for name in (*_DATABASES, *_FILES):
            if (root / name).is_file():
                yield prefix + name, root / name
        for folder in _FOLDERS:
            for p in sorted((root / folder).glob("*.json")):
                yield f"{prefix}{folder}/{p.name}", p
    if (data_dir / LEDGER).is_file():
        yield LEDGER, data_dir / LEDGER


def _database(path: Path) -> bytes:
    """A consistent copy, even while the app is writing, without the list of saved keys."""
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as src, closing(sqlite3.connect(":memory:")) as mem:  # fmt: skip
        src.backup(mem)
        mem.execute("drop table if exists credentials")
        mem.commit()
        mem.execute("vacuum")  # otherwise the deleted rows stay readable inside the file
        return mem.serialize()


def create(data_dir: Path) -> bytes:
    buf = io.BytesIO()
    names = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, path in _members(data_dir):
            z.writestr(name, _database(path) if path.suffix in (".db", ".sqlite") else path.read_bytes())
            names.append(name)
        z.writestr(MANIFEST, json.dumps({"format": FORMAT, "version": VERSION, "files": names,
                                         "at": datetime.now(UTC).isoformat()}))  # fmt: skip
    return buf.getvalue()


def save(data_dir: Path, label: str = "backup") -> Path:
    folder = data_dir / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{label}-{datetime.now(UTC):%Y%m%d-%H%M%S-%f}.zip"
    path.write_bytes(create(data_dir))
    return path


def check(blob: bytes) -> dict[str, Any]:
    """Refuses anything that is not a complete backup made by this app. Returns its manifest."""
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            infos = z.infolist()
            names = [i.filename for i in infos]
            if MANIFEST not in names or len(names) != len(set(names)):
                raise BackupError("This is not a Trading Companion backup file.")
            if any(i.file_size > MAX_FILE for i in infos) or sum(i.file_size for i in infos) > MAX_TOTAL:
                raise BackupError("This backup is too large to be real.")
            manifest: dict[str, Any] = json.loads(z.read(MANIFEST))
            if manifest.get("format") != FORMAT:
                raise BackupError("This backup was made by a newer version of the app. Update the app first.")
            rest = [n for n in names if n != MANIFEST]
            if not all(_allowed(n) for n in rest) or sorted(rest) != sorted(manifest.get("files", [])):
                raise BackupError("This backup holds files that do not belong in it.")
            if z.testzip() is not None:
                raise BackupError("This backup file is damaged.")
            for n in rest:
                if n.endswith((".db", ".sqlite")):
                    _check_database(z.read(n))
            if LEDGER in rest:
                _limits(z.read(LEDGER))
            return manifest
    except (zipfile.BadZipFile, ValueError, KeyError, AttributeError, TypeError, sqlite3.DatabaseError) as e:
        raise BackupError("This is not a Trading Companion backup file, or it is damaged.") from e


def _check_database(blob: bytes) -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(blob)
        if db.execute("pragma quick_check").fetchone()[0] != "ok":
            raise BackupError("A database in this backup is damaged.")


def park(data_dir: Path, blob: bytes) -> dict[str, Any]:
    """Check a backup and keep it for the next start."""
    manifest = check(blob)
    tmp = data_dir / (PENDING + ".tmp")
    tmp.write_bytes(blob)
    tmp.replace(data_dir / PENDING)
    return manifest


def apply_pending(data_dir: Path) -> bool:
    """Called at start, before any database is opened. True if a backup was restored."""
    pending = data_dir / PENDING
    if not pending.exists():
        return False
    blob = pending.read_bytes()
    try:
        check(blob)
    except BackupError as e:
        log.warning("restore skipped: %s", e)
        pending.unlink()
        return False
    save(data_dir, "before-restore")
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for name in z.namelist():
            if name in (MANIFEST, LEDGER):
                continue
            target = data_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            for side in (
                "-wal",
                "-shm",
                "-journal",
            ):  # leftovers of the old database would corrupt the new one
                Path(str(target) + side).unlink(missing_ok=True)
            part = Path(str(target) + ".part")
            part.write_bytes(z.read(name))
            if PurePosixPath(name).name == "state.db" and target.exists():
                _keep_key_list(target, part)  # this PC's saved keys stay usable
            part.replace(target)
        if LEDGER in z.namelist():
            _restore_limits(data_dir, z.read(LEDGER))
    (data_dir / "permissions.sqlite").unlink(missing_ok=True)  # Paper mode until the user says otherwise
    for orders in (data_dir / "orders.sqlite", *(data_dir / "platforms").glob("*/orders.sqlite")):
        orders.unlink(missing_ok=True)  # it belongs to the account data that was just replaced
    pending.unlink()
    return True


def _keep_key_list(old: Path, new: Path) -> None:
    with closing(sqlite3.connect(old)) as src:
        try:
            rows = src.execute("select id, body from credentials").fetchall()
        except sqlite3.OperationalError:
            return  # no keys were ever saved here
    with closing(sqlite3.connect(new)) as db, db:
        db.execute("create table if not exists credentials (id text primary key, body text)")
        db.executemany("insert or replace into credentials values (?, ?)", rows)


def _limits(blob: bytes) -> RiskSettings | None:
    """The risk limits inside a backed-up ledger. ValueError if they are not valid."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(blob)
        row = db.execute("select body from ledger where k='state'").fetchone()
    return None if row is None else LedgerState.model_validate_json(row[0]).settings


def _restore_limits(data_dir: Path, blob: bytes) -> None:
    limits = _limits(blob)
    if limits is None:
        return
    ledger = RiskLedger(data_dir / LEDGER)
    try:
        ledger.change_settings(limits, datetime.now(UTC))
    finally:
        ledger.db.close()
