"""Notifications (T20): desktop toast by default; Telegram, email, Pushover/ntfy through ``apprise`` (optional
extra ``notify``). Quiet hours hold back routine messages; urgent ones always go out.

Approvals from outside the app:
- never from email (anyone who can read the mailbox could approve trades);
- Telegram only from the paired chat AND with the user's PIN (stored as a salted hash, never in plain text).
"""

from __future__ import annotations

import hashlib
import hmac
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from enum import StrEnum
from zoneinfo import ZoneInfo


class Kind(StrEnum):
    SIGNAL = "signal"
    APPROVAL = "approval request"
    FILL = "fill"
    STOP_HIT = "stop hit"
    LIMIT_LOCK = "limit lock"
    CONNECTOR_DOWN = "connector down"
    KILL_SWITCH = "kill switch"
    REPORT = "report"
    STRATEGY_PAUSED = "strategy paused"  # T14: live results left the backtest's range; back to paper


URGENT = frozenset(
    {Kind.APPROVAL, Kind.LIMIT_LOCK, Kind.CONNECTOR_DOWN, Kind.KILL_SWITCH, Kind.STRATEGY_PAUSED}
)


@dataclass(frozen=True)
class Notification:
    kind: Kind
    title: str
    body: str
    at: datetime

    @property
    def urgent(self) -> bool:
        return self.kind in URGENT


Sender = Callable[[Notification], bool]


def apprise_sender(urls: Sequence[str]) -> Sender:
    """Send through apprise (``pip install .[notify]``). URLs hold the channel tokens: keep them in the secrets
    store, never in settings files or logs."""
    import apprise  # type: ignore[import-not-found, unused-ignore]

    a = apprise.Apprise()
    for u in urls:
        a.add(u)

    def send(n: Notification) -> bool:
        return bool(a.notify(title=n.title, body=n.body))

    return send


@dataclass
class Notifier:
    senders: list[Sender]
    kinds: frozenset[Kind] = frozenset(Kind)
    quiet_start: time | None = None  # e.g. 22:00
    quiet_end: time | None = None  # e.g. 07:00
    tz: str = "UTC"
    held: list[Notification] = field(default_factory=list)
    sent: list[Notification] = field(default_factory=list)
    failures: int = 0

    def in_quiet_hours(self, at: datetime) -> bool:
        if self.quiet_start is None or self.quiet_end is None:
            return False
        t = at.astimezone(ZoneInfo(self.tz)).time()
        if self.quiet_start <= self.quiet_end:
            return self.quiet_start <= t < self.quiet_end
        return t >= self.quiet_start or t < self.quiet_end  # crosses midnight

    def notify(self, kind: Kind, title: str, body: str, at: datetime | None = None) -> bool:
        n = Notification(kind, title, body, at or datetime.now(UTC))
        if kind not in self.kinds and not n.urgent:
            return False
        if self.in_quiet_hours(n.at) and not n.urgent:
            self.held.append(n)
            return False
        return self._send(n)

    def flush_held(self, at: datetime) -> int:
        """Send what quiet hours held back, as one summary message."""
        if not self.held or self.in_quiet_hours(at):
            return 0
        lines = [f"{h.at:%H:%M} {h.title}" for h in self.held]
        count = len(self.held)
        self.held.clear()
        self._send(Notification(Kind.REPORT, f"{count} messages while you were away", "\n".join(lines), at))
        return count

    def _send(self, n: Notification) -> bool:
        ok = False
        for s in self.senders:
            try:
                ok = s(n) or ok
            except Exception:  # a broken channel must never stop trading or other channels
                self.failures += 1
        if ok:
            self.sent.append(n)
        return ok


# ---------------------------------------------------------------- remote approvals


def hash_pin(pin: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, 200_000)
    return salt.hex() + ":" + digest.hex()


def check_pin(pin: str, stored: str) -> bool:
    salt_hex, digest_hex = stored.split(":")
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt_hex), 200_000)
    return hmac.compare_digest(digest.hex(), digest_hex)


class RemoteApprovalRefused(PermissionError):
    pass


@dataclass
class RemoteApprovals:
    paired_chat: str | None = None
    pin_hash: str | None = None
    max_bad_pins: int = 3
    _bad: int = 0

    def pair(self, chat_id: str, pin: str) -> None:
        if len(pin) < 6 or not pin.isdigit():
            raise ValueError("PIN must be at least 6 digits")
        self.paired_chat, self.pin_hash, self._bad = chat_id, hash_pin(pin), 0

    def check(self, channel: str, *, chat_id: str | None = None, pin: str | None = None) -> None:
        """Raise ``RemoteApprovalRefused`` unless this approval may be accepted."""
        if channel == "app":
            return
        if channel == "email":
            raise RemoteApprovalRefused("Trades can't be approved by email. Open the app to approve.")
        if channel != "telegram":
            raise RemoteApprovalRefused(f"Approvals are not accepted from {channel}")
        if self.paired_chat is None or self.pin_hash is None:
            raise RemoteApprovalRefused("Telegram is not paired with a PIN")
        if self._bad >= self.max_bad_pins:
            raise RemoteApprovalRefused("Telegram approvals locked after wrong PINs: re-pair in the app")
        if chat_id != self.paired_chat:
            raise RemoteApprovalRefused("Approval came from a chat that is not paired")
        if pin is None or not check_pin(pin, self.pin_hash):
            self._bad += 1
            raise RemoteApprovalRefused("Wrong PIN")
        self._bad = 0
