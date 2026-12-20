"""Secrets vault (T21). Secret values live only in the OS credential store (Windows Credential Manager / macOS
Keychain via ``keyring``). The app keeps and returns only a ``CredentialRef``: id, kind, label, a masked hint.
Nothing ever reads a secret back out through the API: storing is write-only."""

from __future__ import annotations

import json
import secrets
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from app.domain.base import DomainModel

SERVICE = "TradingCompanion"


class CredentialKind(StrEnum):
    EXCHANGE_API_KEY = "exchange_api_key"
    EXCHANGE_API_SECRET = "exchange_api_secret"
    EXCHANGE_PASSPHRASE = "exchange_passphrase"  # OKX and KuCoin keys have one
    DATA_API_KEY = "data_api_key"  # e.g. Finnhub
    NOTIFY_URL = "notify_url"  # apprise URL with a bot token inside
    LLM_API_KEY = "llm_api_key"  # Anthropic, for the headline tagger (T08)
    CRYPTOPANIC_TOKEN = "cryptopanic_token"
    ALPACA_KEY_ID = "alpaca_key_id"
    ALPACA_SECRET = "alpaca_secret"
    MASSIVE_API_KEY = "massive_api_key"
    CTRADER_CLIENT_ID = "ctrader_client_id"
    CTRADER_CLIENT_SECRET = "ctrader_client_secret"
    CTRADER_ACCESS_TOKEN = "ctrader_access_token"
    CTRADER_REFRESH_TOKEN = "ctrader_refresh_token"


class CredentialRef(DomainModel):
    id: str
    kind: CredentialKind
    label: str
    hint: str  # last 4 characters only, e.g. "…a1b2"
    created_at: datetime


class SecretBackend(Protocol):
    def set_password(self, service: str, username: str, password: str) -> None: ...
    def get_password(self, service: str, username: str) -> str | None: ...
    def delete_password(self, service: str, username: str) -> None: ...


class MemoryBackend:
    """For tests only."""

    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, username: str, password: str) -> None:
        self.data[(service, username)] = password

    def get_password(self, service: str, username: str) -> str | None:
        return self.data.get((service, username))

    def delete_password(self, service: str, username: str) -> None:
        self.data.pop((service, username), None)


def keyring_backend() -> SecretBackend:
    import keyring

    return keyring.get_keyring()


class Vault:
    def __init__(self, backend: SecretBackend, index: Path | str = ":memory:",
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 on_store: Callable[[str], None] | None = None) -> None:  # fmt: skip
        self.backend = backend
        self.db = sqlite3.connect(str(index), check_same_thread=False)
        self.db.execute("create table if not exists credentials (id text primary key, body text)")
        self._clock = clock
        self._on_store = on_store  # e.g. AuditLog.add_secret, so the value is masked in every log

    def store(self, kind: CredentialKind, label: str, value: str) -> CredentialRef:
        value = value.strip()
        if len(value) < 8:
            raise ValueError("That doesn't look like a complete key")
        ref = CredentialRef(id="cred_" + secrets.token_hex(8), kind=kind, label=label[:60],
                            hint="…" + value[-4:], created_at=self._clock())  # fmt: skip
        self.backend.set_password(SERVICE, ref.id, value)
        with self.db:
            self.db.execute("insert into credentials values (?, ?)", (ref.id, ref.model_dump_json()))
        if self._on_store:
            self._on_store(value)
        return ref

    def refs(self) -> list[CredentialRef]:
        return [
            CredentialRef.model_validate(json.loads(b))
            for (b,) in self.db.execute("select body from credentials order by id")
        ]

    def reveal(self, ref_id: str) -> str:
        """Core-internal use only (e.g. a connector logging in). Never wire this to an endpoint."""
        v = self.backend.get_password(SERVICE, ref_id)
        if v is None:
            raise KeyError(ref_id)
        return v

    def latest(self, kind: CredentialKind) -> str | None:
        """Core-internal: the newest stored secret of this kind (e.g. to start a news feed), or None."""
        refs = sorted((r for r in self.refs() if r.kind is kind), key=lambda r: r.created_at)
        for r in reversed(refs):
            try:
                return self.reveal(r.id)
            except KeyError:
                continue
        return None

    def delete(self, ref_id: str) -> bool:
        with self.db:
            n = self.db.execute("delete from credentials where id = ?", (ref_id,)).rowcount
        if n:
            self.backend.delete_password(SERVICE, ref_id)
        return bool(n)
