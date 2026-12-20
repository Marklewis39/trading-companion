"""Registry of connector factories, so the app can create connectors by name ("paper", "mt5", "ccxt")."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from .base import Connector

ConnectorFactory = Callable[..., Connector]
F = TypeVar("F", bound=ConnectorFactory)

_REGISTRY: dict[str, ConnectorFactory] = {}


def register(name: str) -> Callable[[F], F]:
    def deco(factory: F) -> F:
        if name in _REGISTRY and _REGISTRY[name] is not factory:
            raise ValueError(f"connector '{name}' is already registered")
        _REGISTRY[name] = factory
        return factory

    return deco


def create(name: str, **kwargs: Any) -> Connector:
    try:
        factory = _REGISTRY[name]
    except KeyError:
        known = ", ".join(sorted(_REGISTRY)) or "none"
        raise KeyError(f"unknown connector '{name}' (available: {known})") from None
    return factory(**kwargs)


def available() -> list[str]:
    return sorted(_REGISTRY)
