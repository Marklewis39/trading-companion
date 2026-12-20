"""Append-only, hash-chained audit log (T20).

Each row stores ``hash = sha256(prev_hash + event_json)``. Changing, deleting or reordering any row breaks the
chain, and ``verify()`` says where. Secrets are redacted BEFORE anything is written: keys that look like
credentials, and any value registered with ``add_secret`` (e.g. an API key loaded at start-up).
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

GENESIS = "0" * 64
REDACTED = "***"
_SECRET_KEY = re.compile(
    r"(pass(word|phrase)?|secret|token|api[_-]?key|private[_-]?key|pin|otp|auth|credential|cookie|session[_-]?id)",
    re.I,
)


class AuditType(StrEnum):
    SETTING_CHANGED = "SETTING_CHANGED"
    PERMISSION_CHANGED = "PERMISSION_CHANGED"
    SIGNAL_CREATED = "SIGNAL_CREATED"
    RISK_REJECTED = "RISK_REJECTED"
    ORDER_SENT = "ORDER_SENT"
    FILL = "FILL"
    CLOSE = "CLOSE"
    KILL_SWITCH = "KILL_SWITCH"
    MODE_CHANGED = "MODE_CHANGED"
    STRATEGY_STATUS_CHANGED = "STRATEGY_STATUS_CHANGED"
    CONNECTOR_ERROR = "CONNECTOR_ERROR"
    ORDER_EVENT = "ORDER_EVENT"  # other order lifecycle steps (approval requested, expired, …)
    POSITION_EVENT = "POSITION_EVENT"  # adopted, managed, mismatch


# execution-engine event names → audit types
ENGINE_EVENTS: dict[str, AuditType] = {
    "order_created": AuditType.SIGNAL_CREATED,
    "order_rejected": AuditType.RISK_REJECTED,
    "presend_audit_failed": AuditType.RISK_REJECTED,
    "order_sending": AuditType.ORDER_SENT,
    "order_filled": AuditType.FILL,
    "order_found_after_timeout": AuditType.FILL,
    "position_closed_by_platform": AuditType.CLOSE,
    "naked_position_closed": AuditType.CLOSE,
    "stop_all_closed": AuditType.KILL_SWITCH,
    "auto_paused": AuditType.MODE_CHANGED,
    "order_unknown": AuditType.CONNECTOR_ERROR,
    "order_unknown_gave_up": AuditType.CONNECTOR_ERROR,
    "position_adopted": AuditType.POSITION_EVENT,
    "reconcile_mismatch": AuditType.POSITION_EVENT,
    "stop_change_refused": AuditType.POSITION_EVENT,
}


def redact(value: Any, secrets: frozenset[str] = frozenset()) -> Any:
    if isinstance(value, dict):
        return {k: (REDACTED if _SECRET_KEY.search(str(k)) else redact(v, secrets)) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v, secrets) for v in value]
    if isinstance(value, str):
        for s in secrets:
            if s and s in value:
                value = value.replace(s, REDACTED)
        return value
    return value


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


class AuditLog:
    def __init__(
        self, path: Path | str = ":memory:", clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute(
            "create table if not exists audit_events (id integer primary key autoincrement, at text not null, "
            "type text not null, name text not null, body text not null, prev text not null, hash text not null)"
        )
        self.db.execute(
            "create index if not exists audit_coid on audit_events (json_extract(body, '$.client_order_id'))"
        )
        self._clock = clock
        self._secrets: set[str] = set()

    def add_secret(self, value: str) -> None:
        """Register a secret value so it is masked wherever it appears in event text."""
        if len(value) >= 6:
            self._secrets.add(value)

    def clean(self, data: dict[str, Any]) -> Any:
        """The same redaction the log applies, for data sent anywhere else (e.g. the live event stream)."""
        return redact(data, frozenset(self._secrets))

    def _last_hash(self) -> str:
        row = self.db.execute("select hash from audit_events order by id desc limit 1").fetchone()
        return row[0] if row else GENESIS

    def append(self, type_: AuditType, name: str, data: dict[str, Any]) -> str:
        at = self._clock().isoformat()
        body = _canonical(redact(data, frozenset(self._secrets)))
        prev = self._last_hash()
        h = hashlib.sha256(
            (prev + _canonical({"at": at, "type": type_.value, "name": name, "body": body})).encode()
        ).hexdigest()
        with self.db:
            self.db.execute(
                "insert into audit_events (at, type, name, body, prev, hash) values (?, ?, ?, ?, ?, ?)",
                (at, type_.value, name, body, prev, h),
            )
        return h

    def __call__(self, event: str, data: dict[str, Any]) -> None:
        """Lets the execution engine write here directly (its ``audit`` callback)."""
        self.append(ENGINE_EVENTS.get(event, AuditType.ORDER_EVENT), event, data)

    def verify(self) -> int | None:
        """None when the chain is intact, else the id of the first row that does not match."""
        prev = GENESIS
        for id_, at, type_, name, body, stored_prev, stored in self.db.execute(
            "select id, at, type, name, body, prev, hash from audit_events order by id"
        ):
            expect = hashlib.sha256(
                (prev + _canonical({"at": at, "type": type_, "name": name, "body": body})).encode()
            ).hexdigest()
            if stored_prev != prev or stored != expect:
                return int(id_)
            prev = stored
        return None

    def events(
        self, *, client_order_id: str | None = None, type_: AuditType | None = None
    ) -> list[dict[str, Any]]:
        q = "select id, at, type, name, body from audit_events where 1=1"
        args: list[str] = []
        if client_order_id is not None:
            q += " and json_extract(body, '$.client_order_id') = ?"
            args.append(client_order_id)
        if type_ is not None:
            q += " and type = ?"
            args.append(type_.value)
        rows = self.db.execute(q + " order by id", args).fetchall()
        return [{"id": r[0], "at": r[1], "type": r[2], "name": r[3], **json.loads(r[4])} for r in rows]

    def export_json(self, path: Path) -> int:
        rows = self.db.execute(
            "select id, at, type, name, body, prev, hash from audit_events order by id"
        ).fetchall()
        out = [
            {
                "id": r[0],
                "at": r[1],
                "type": r[2],
                "name": r[3],
                "data": json.loads(r[4]),
                "prev": r[5],
                "hash": r[6],
            }
            for r in rows
        ]
        path.write_text(json.dumps(out, indent=1), encoding="utf-8")
        return len(out)
