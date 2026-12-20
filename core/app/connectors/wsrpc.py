"""Request/answer over one WebSocket that carries JSON messages (Deriv, cTrader): matches answers to requests by
id, hands every message to a listener (prices, fills), keeps the line alive and fails waiting requests when it drops."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
from collections.abc import Awaitable, Callable
from typing import Any

from .errors import ConnectionLost

Dial = Callable[[str], Awaitable[Any]]


async def dial(url: str) -> Any:
    import websockets

    return await websockets.connect(url, max_size=None, open_timeout=15)


class JsonSocket:
    def __init__(
        self,
        url: str,
        id_field: str,
        *,
        on_message: Callable[[dict[str, Any]], None] = lambda m: None,
        ping: dict[str, Any] | None = None,
        ping_every: float = 20.0,
        dial: Dial = dial,
    ) -> None:
        self.url, self.id_field, self.on_message = url, id_field, on_message
        self._ping, self._ping_every, self._dial = ping, ping_every, dial
        self._ids = itertools.count(1)
        self._waiting: dict[Any, asyncio.Future[dict[str, Any]]] = {}
        self._tasks: list[asyncio.Task[None]] = []
        self._ws: Any = None

    @property
    def open(self) -> bool:
        return self._ws is not None

    def next_id(self) -> int:
        return next(self._ids)

    async def connect(self) -> None:
        try:
            self._ws = await self._dial(self.url)
        except Exception as e:
            raise ConnectionLost(f"could not connect ({type(e).__name__})") from e
        self._tasks = [asyncio.create_task(self._read())]
        if self._ping is not None:
            self._tasks.append(asyncio.create_task(self._keep_alive()))

    async def close(self) -> None:
        for t in self._tasks:
            t.cancel()
        self._tasks = []
        await self._dropped()

    async def _dropped(self) -> None:
        ws, self._ws = self._ws, None
        for f in self._waiting.values():
            if not f.done():
                f.set_exception(ConnectionLost("the connection dropped"))
        self._waiting.clear()
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()

    async def _read(self) -> None:
        with contextlib.suppress(Exception):
            async for raw in self._ws:
                with contextlib.suppress(ValueError, TypeError, AttributeError, KeyError):
                    msg = json.loads(raw)
                    f = self._waiting.pop(msg.get(self.id_field), None)
                    if f is not None and not f.done():
                        f.set_result(msg)
                    self.on_message(msg)
        await self._dropped()

    async def _keep_alive(self) -> None:
        with contextlib.suppress(ConnectionLost):
            while True:
                await asyncio.sleep(self._ping_every)
                await self.send(self._ping or {})

    async def send(self, msg: dict[str, Any]) -> None:
        if self._ws is None:
            raise ConnectionLost("not connected")
        try:
            await self._ws.send(json.dumps(msg))
        except Exception as e:
            await self._dropped()
            raise ConnectionLost(f"the connection dropped ({type(e).__name__})") from e

    async def request(
        self, msg: dict[str, Any], *, msg_id: Any = None, timeout: float = 15
    ) -> dict[str, Any]:
        mid = msg_id if msg_id is not None else self.next_id()
        f: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._waiting[mid] = f
        try:
            await self.send(msg | {self.id_field: mid})
            return await asyncio.wait_for(f, timeout)
        except TimeoutError as e:
            raise ConnectionLost("no answer in time") from e
        finally:
            self._waiting.pop(mid, None)
