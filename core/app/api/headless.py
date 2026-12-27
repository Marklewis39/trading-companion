"""Server (VPS) mode (T25): what the core does differently when no desktop window looks after it.

- The access link stays the same after a restart: its token is kept in ``headless.token`` in the data folder, readable
  by this user only. Delete the file and restart to lock out everyone who had the link.
- The panel itself is served on the same local port, so a browser at the other end of an SSH tunnel is enough. The
  core still listens on 127.0.0.1 only: there is no port to find from outside.
- A lost MetaTrader 5 is reconnected (and started again if it was closed). Meanwhile nothing is sent to it. If another
  account is logged in than the one the core started with, it stays disconnected and says so.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from app.connectors.errors import AuthFailed, ConnectionLost, ConnectorError
from app.connectors.reconnect import backoff_delays
from app.execution import ExecutionEngine

log = logging.getLogger("app.headless")
HOLD = "connection"
RESTART = 4  # exit code: nothing is wrong, start me again


def token(data_dir: Path) -> str:
    path = data_dir / "headless.token"
    if path.exists():
        saved = path.read_text(encoding="ascii").strip()
        if len(saved) >= 40:
            return saved
    new = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(new)
    return new


def ui_folder() -> Path | None:
    """The built panel: inside the packaged core, or ``desktop/dist`` when run from source."""
    bundled = getattr(sys, "_MEIPASS", None)
    folder = Path(bundled) / "ui" if bundled else Path(__file__).resolve().parents[3] / "desktop" / "dist"
    return folder if (folder / "index.html").exists() else None


async def connect_patiently[T](connect: Callable[[], Awaitable[T]],
                               sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> T:  # fmt: skip
    """After a reboot MetaTrader 5 needs a while to start and log in: keep trying, at most a minute apart."""
    for delay in backoff_delays(base=5, cap=60):
        try:
            return await connect()
        except (ConnectorError, TimeoutError) as e:
            log.warning("MetaTrader 5 is not ready (%s); trying again in %.0f s", type(e).__name__, delay)
            await sleep(delay)
    raise AssertionError("unreachable")


async def restart_when_ready(connect: Callable[[], Awaitable[Any]], may_connect: Callable[[], bool], *, every: float = 15,
                             sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:  # fmt: skip
    """The app started without MetaTrader 5 and shows made-up prices. As soon as MetaTrader answers, end the core:
    the desktop window starts it again, this time on real prices."""
    while True:
        await sleep(every)
        if not may_connect():
            continue
        try:
            live, _ = await connect()
        except (ConnectorError, TimeoutError):
            continue
        with contextlib.suppress(Exception):
            await live.disconnect()
        log.warning("MetaTrader 5 is ready: starting again on real prices")
        raise SystemExit(RESTART)


async def keep_connected(live: Any, account_id: str | None, engine: ExecutionEngine, *, every: float = 10,
                         name: str = "MetaTrader 5", may_connect: Callable[[], bool] = lambda: True,
                         sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:  # fmt: skip
    """Watch the platform and reconnect it. Orders are held back from the moment it is found missing.

    ``account_id`` None: a price connection without an account, where only the line itself is watched.
    ``may_connect``: connecting starts MetaTrader when it is closed. With a user at the screen that must be their choice."""
    delays = backoff_delays(base=5, cap=60)
    while True:
        try:
            if not live.connected:
                if not may_connect():
                    raise ConnectionLost(f"{name} is closed")
                await asyncio.wait_for(live.connect(), 90)
            if account_id is not None:
                acct = await asyncio.wait_for(live.account(), 20)
                if acct.account_id != account_id:
                    raise AuthFailed("another account is logged in")
        except (ConnectorError, TimeoutError) as e:
            if HOLD not in engine.holds:
                log.warning("lost %s (%s); no orders are sent until it is back", name, type(e).__name__)
            other = isinstance(e, AuthFailed)
            engine.holds[HOLD] = (f"{name} is not logged in to the account the app started with" if other
                                  else f"The connection to {name} is lost")  # fmt: skip
            with contextlib.suppress(Exception):
                await asyncio.wait_for(live.disconnect(), 20)
            await sleep(next(delays))
            continue
        if engine.holds.pop(HOLD, None):
            log.warning("%s is connected again", name)
            delays = backoff_delays(base=5, cap=60)
        await sleep(every)
