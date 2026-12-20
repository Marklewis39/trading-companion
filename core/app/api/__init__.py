"""Local API server, auth and secrets vault (T21)."""

from .auth import APP_SCOPES, EXTENSION_SCOPES, Auth, Principal, RateLimiter, Scope
from .events import EventBus
from .vault import CredentialKind, CredentialRef, MemoryBackend, Vault, keyring_backend

__all__ = [
    "APP_SCOPES",
    "EXTENSION_SCOPES",
    "Auth",
    "CredentialKind",
    "CredentialRef",
    "EventBus",
    "MemoryBackend",
    "Principal",
    "RateLimiter",
    "Scope",
    "Vault",
    "keyring_backend",
]
