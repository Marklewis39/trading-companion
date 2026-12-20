"""Alerts to the user's phone (T20/T23/T26), through ``apprise``: ntfy, Telegram, email, Pushover and many more.

- Nothing is sent until the user adds a channel. Its link holds a secret, so it lives in the vault and is never shown
  again.
- A code proves that messages really arrive: the app sends six digits, the user types them back. Adding or removing a
  channel asks for a new code.
- Messages say what happened (market, side, result). They never hold account numbers, balances or keys.
- A channel that fails never holds up trading: sending happens in its own thread.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import secrets
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.journal.notify import Kind, Notification, Notifier, Sender, apprise_sender

from .vault import CredentialKind, Vault

log = logging.getLogger("app.alerts")
CODE_TTL = timedelta(minutes=10)
MAX_TRIES = 5


class AlertError(ValueError):
    """With a plain-language message."""


def message(event: str, d: dict[str, Any]) -> tuple[Kind, str, str] | None:
    """What the phone shows for an engine event, or None for the ones that stay in the app."""
    sym = str(d.get("symbol", ""))
    match event:
        case "approval_requested":
            return (
                Kind.APPROVAL,
                f"{sym}: a trade waits for your OK",
                "Open the app to approve it. It expires in two minutes.",
            )
        case "order_filled":
            return Kind.FILL, f"{sym}: trade opened", f"Filled at {d.get('price', 'the market price')}."
        case "position_closed_by_platform":
            net = str(d.get("net", "0"))
            return Kind.STOP_HIT, f"{sym}: trade closed", f"Result after costs: {net}."
        case "naked_position_closed":
            return (
                Kind.LIMIT_LOCK,
                f"{sym}: closed for safety",
                "The platform did not take the stop-loss, so the trade was closed.",
            )
        case "auto_paused" | "reconcile_mismatch":
            return (
                Kind.LIMIT_LOCK,
                "Auto is paused",
                "The app and the platform disagree about open trades. Check them.",
            )
        case "order_unknown_gave_up":
            return (
                Kind.CONNECTOR_DOWN,
                f"{sym}: no answer about an order",
                "Check in the platform whether the trade is open.",
            )
        case "stop_all_closed":
            return Kind.KILL_SWITCH, "Emergency stop", "The bot's trades were closed."
        case "kill_switch":
            return (
                Kind.KILL_SWITCH,
                "Kill switch used",
                "New trades are blocked until you switch trading on again.",
            )
        case "copy_danger" | "copy_stopped":
            return (
                Kind.LIMIT_LOCK,
                "Copying needs a look",
                str(d.get("reason", "Open the app for the details."))[:200],
            )
        case "strategy_paused":
            return (
                Kind.STRATEGY_PAUSED,
                "A strategy is back on paper",
                str(d.get("reason", "Open the app for the details."))[:200],
            )
        case "system_check_failed":
            return (
                Kind.CONNECTOR_DOWN,
                "The system check failed",
                "Orders to a connected account are held back.",
            )
    return None


class PhoneAlerts:
    def __init__(self, vault: Vault, path: Path | None, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 make: Callable[[list[str]], Sender] = apprise_sender) -> None:  # fmt: skip
        self.vault, self.path, self.clock, self._make = vault, path, clock, make
        self.state: dict[str, Any] = {
            "confirmed": None,
            "quiet_start": None,
            "quiet_end": None,
            "tz": "UTC",
            "review": None,
        }
        if path is not None and path.exists():
            try:
                self.state |= json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                log.warning("alerts.json is unreadable: phone alerts have to be confirmed again")
        self._code: tuple[str, datetime, int] | None = None  # code, sent at, tries
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="alerts")
        self.notifier = Notifier([])
        self.reload()

    def _refs(self) -> list[str]:
        return sorted(r.id for r in self.vault.refs() if r.kind is CredentialKind.NOTIFY_URL)

    def reload(self) -> None:
        """After a channel or the quiet hours changed."""
        urls = []
        for ref in self._refs():
            try:
                urls.append(self.vault.reveal(ref))
            except KeyError:
                continue
        senders: list[Sender] = []
        if urls:
            try:
                senders = [self._make(urls)]
            except ImportError:
                log.warning("apprise is not installed: phone alerts are off")
        start, end = self.state["quiet_start"], self.state["quiet_end"]
        held = self.notifier.held
        self.notifier = Notifier(senders, quiet_start=time.fromisoformat(start) if start else None,
                                 quiet_end=time.fromisoformat(end) if end else None, tz=self.state["tz"], held=held)  # fmt: skip

    def _save(self) -> None:
        if self.path is not None:
            self.path.write_text(json.dumps(self.state, indent=2), encoding="utf-8")

    @property
    def confirmed(self) -> bool:
        refs = self._refs()
        return bool(refs) and self.state["confirmed"] == refs

    def set_quiet(self, start: str | None, end: str | None, tz: str) -> None:
        try:
            ZoneInfo(tz)
            for t in (start, end):
                if t:
                    time.fromisoformat(t)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise AlertError("Quiet hours need times such as 22:00 and a known time zone.") from e
        self.state |= {"quiet_start": start or None, "quiet_end": end or None, "tz": tz}
        self._save()
        self.reload()

    def view(self) -> dict[str, Any]:
        return {"channels": [{"id": r.id, "label": r.label} for r in self.vault.refs() if r.kind is CredentialKind.NOTIFY_URL],
                "confirmed": self.confirmed, "quiet_start": self.state["quiet_start"], "quiet_end": self.state["quiet_end"],
                "tz": self.state["tz"], "held": len(self.notifier.held)}  # fmt: skip

    # ------------------------------------------------------------ proof that messages arrive

    async def send_code(self) -> None:
        self.reload()
        if not self.notifier.senders:
            raise AlertError("Add a channel first.")
        code = f"{secrets.randbelow(1_000_000):06d}"
        n = Notification(
            Kind.APPROVAL, "Trading Companion", f"Your code is {code}. Type it in the app.", self.clock()
        )
        ok = await asyncio.get_running_loop().run_in_executor(self._pool, self.notifier._send, n)
        if not ok:
            raise AlertError(
                "The message could not be sent. Check the channel's link and your internet connection."
            )
        self._code = (code, self.clock(), 0)

    def confirm(self, code: str) -> bool:
        if self._code is None:
            raise AlertError("Ask for a code first.")
        want, at, tries = self._code
        if self.clock() - at > CODE_TTL or tries >= MAX_TRIES:
            self._code = None
            raise AlertError("That code is no longer valid. Ask for a new one.")
        if not hmac.compare_digest(want.encode(), code.strip().encode()):
            self._code = (want, at, tries + 1)
            return False
        self._code = None
        self.state["confirmed"] = self._refs()
        self._save()
        return True

    # ------------------------------------------------------------ sending

    def event(self, event: str, data: dict[str, Any]) -> None:
        """Called for every engine event; returns at once."""
        m = message(event, data)
        if m is not None:
            self.send(*m)

    def send(self, kind: Kind, title: str, body: str) -> None:
        if self.notifier.senders:
            self._pool.submit(self.notifier.notify, kind, title, body, self.clock())

    async def run(self) -> None:
        """Quiet hours end, and the weekly review on Saturday morning."""
        while True:
            self.tick()
            await asyncio.sleep(60)

    def tick(self) -> None:
        now = self.clock()
        if not self.notifier.senders:
            return
        self._pool.submit(self.notifier.flush_held, now)
        local = now.astimezone(ZoneInfo(self.state["tz"]))
        week = local.strftime("%G-%V")
        if local.weekday() == 5 and local.hour >= 8 and self.state["review"] != week:
            self.state["review"] = week
            self._save()
            self.send(
                Kind.REPORT,
                "Your weekly review is ready",
                "Open the Journal to see what worked and what did not.",
            )
