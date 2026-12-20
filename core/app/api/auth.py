"""Tokens, scopes, extension pairing and rate limits for the local API (T21).

- The desktop shell gets a one-time full-scope token at start-up (stdout handshake).
- The browser extension pairs with a 6-digit code shown in the app and gets a token that can READ, APPROVE a trade the
  bot already proposed, SIMULATE a plan (nothing is sent) and STOP (the kill switch). It can never change settings,
  permissions or keys, start a trade, or switch trading on again after a stop.
- Only SHA-256 hashes of tokens are kept; comparison is constant-time. Pairings survive a restart: their hashes are in
  ``pairings.json`` in the data folder.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

log = logging.getLogger("app.api")


class Scope(StrEnum):
    READ = "read"
    APPROVE = "approve"  # approve/reject pending trades
    SIMULATE = "simulate"  # run the planner; sends nothing
    STOP = "stop"  # kill switch
    TRADE = "trade"  # submit trades, planner send
    SETTINGS = "settings"  # risk settings, permissions, credentials


APP_SCOPES = frozenset(Scope)
EXTENSION_SCOPES = frozenset({Scope.READ, Scope.APPROVE, Scope.SIMULATE, Scope.STOP})
# The id Chrome derives from the public key in desktop/extension/manifest.json: the same on every PC.
EXTENSION_ID = "knkjcfmcfiagjcpahicldlnkcdhfbinm"
EXT = "extension:"
PAIRING_TTL = 120.0
PAIRING_ATTEMPTS = 5


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass
class Principal:
    name: str  # "app" or "extension:<id>"
    scopes: frozenset[Scope]


@dataclass
class Auth:
    clock: Callable[[], float] = time.monotonic
    store: Path | None = None  # where pairings are kept (hashes only)
    _tokens: dict[str, Principal] = field(default_factory=dict)  # hash → principal
    _pairing: tuple[str, float, str] | None = None  # (code, expires, extension id)
    _pair_attempts: int = 0

    def __post_init__(self) -> None:
        if self.store is None or not self.store.exists():
            return
        try:
            saved = json.loads(self.store.read_text(encoding="utf-8"))
            for h, ext in saved.items():
                if len(h) == 64 and isinstance(ext, str):
                    self._tokens[h] = Principal(EXT + ext, EXTENSION_SCOPES)
        except (OSError, ValueError, AttributeError):
            log.warning("pairings.json is not readable: the browser extension has to be connected again")

    def _save(self) -> None:
        if self.store is None:
            return
        rows = {h: p.name.removeprefix(EXT) for h, p in self._tokens.items() if p.name.startswith(EXT)}
        tmp = self.store.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows), encoding="utf-8")
        tmp.replace(self.store)

    def paired(self) -> list[str]:
        return sorted({p.name.removeprefix(EXT) for p in self._tokens.values() if p.name.startswith(EXT)})

    def pairing_with(self, extension_id: str) -> bool:
        """True while a code for this extension is on the user's screen: only then may it talk to us unpaired."""
        return (
            self._pairing is not None
            and self._pairing[2] == extension_id
            and self.clock() <= self._pairing[1]
        )

    def issue_app_token(self) -> str:
        token = secrets.token_urlsafe(32)
        self._tokens[_h(token)] = Principal("app", APP_SCOPES)
        return token

    def accept_app_token(self, token: str) -> None:
        """Server mode: the token kept in the data folder, so the link survives a restart."""
        self._tokens[_h(token)] = Principal("app", APP_SCOPES)

    def principal(self, token: str | None) -> Principal | None:
        if not token:
            return None
        th = _h(token)
        for stored, p in self._tokens.items():
            if hmac.compare_digest(stored, th):
                return p
        return None

    def revoke(self, name: str) -> int:
        gone = [h for h, p in self._tokens.items() if p.name == name]
        for h in gone:
            del self._tokens[h]
        if gone and name.startswith(EXT):
            self._save()
        return len(gone)

    # ------------------------------------------------------------ extension pairing

    def start_pairing(self, extension_id: str) -> str:
        """Called from the desktop app (full scope). Returns the code to SHOW to the user."""
        code = f"{secrets.randbelow(1_000_000):06d}"
        self._pairing = (code, self.clock() + PAIRING_TTL, extension_id)
        self._pair_attempts = 0
        return code

    def complete_pairing(self, extension_id: str, code: str) -> str | None:
        """Called by the extension. One code, 2 minutes, 5 tries; then pairing must restart in the app."""
        if self._pairing is None:
            return None
        want, expires, ext = self._pairing
        self._pair_attempts += 1
        if self.clock() > expires or self._pair_attempts > PAIRING_ATTEMPTS:
            self._pairing = None
            return None
        if ext != extension_id or not hmac.compare_digest(want, code):
            return None
        self._pairing = None
        self.revoke(f"extension:{extension_id}")
        token = secrets.token_urlsafe(32)
        self._tokens[_h(token)] = Principal(f"extension:{extension_id}", EXTENSION_SCOPES)
        self._save()
        return token


@dataclass
class RateLimiter:
    """At most ``limit`` calls per ``window`` seconds per key (sliding window)."""

    limit: int
    window: float
    clock: Callable[[], float] = time.monotonic
    _hits: dict[str, deque[float]] = field(default_factory=dict)

    def allow(self, key: str) -> bool:
        now = self.clock()
        q = self._hits.setdefault(key, deque())
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True
