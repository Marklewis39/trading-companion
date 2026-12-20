"""Broker and exchange connectors (T02-T06). Importing this package registers the built-in ones."""

import contextlib

from . import alpaca as _alpaca  # noqa: F401  (registers "alpaca")
from . import ctrader as _ctrader  # noqa: F401  (registers "ctrader")
from . import deriv as _deriv  # noqa: F401  (registers "deriv")
from . import manual as _manual  # noqa: F401  (registers "manual")
from . import mt4 as _mt4  # noqa: F401  (registers "mt4")
from . import mt5 as _mt5  # noqa: F401  (registers "mt5")

with contextlib.suppress(ImportError):  # optional dependency: pip install -e core[crypto]
    from . import crypto as _crypto  # noqa: F401  (registers "ccxt")
from . import paper as _paper  # noqa: F401  (registers "paper")
from .base import Capability, Connector, InMemoryBarSource
from .registry import available, create, register

__all__ = ["Capability", "Connector", "InMemoryBarSource", "available", "create", "register"]
