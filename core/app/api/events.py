"""In-process event bus feeding the ``/v1/stream`` WebSocket: order updates, approvals, alerts, throttled ticks."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

TICK_INTERVAL = 0.25  # seconds between ticks per symbol (UI never needs more)
QUEUE_SIZE = 1000


class EventBus:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._subs: set[asyncio.Queue[dict[str, Any]]] = set()
        self._last_tick: dict[str, float] = {}
        self._held: dict[str, dict[str, Any]] = {}  # newest tick not sent yet because of the limit
        self._clock = clock

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(QUEUE_SIZE)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subs.discard(q)

    @property
    def subscribers(self) -> int:
        return len(self._subs)

    def publish(self, kind: str, data: dict[str, Any]) -> None:
        msg = {"kind": kind, "data": data}
        for q in self._subs:
            if q.full():  # a slow client loses its oldest messages, never blocks the engine
                q.get_nowait()
            q.put_nowait(msg)

    def publish_tick(self, symbol: str, data: dict[str, Any]) -> bool:
        now = self._clock()
        if now - self._last_tick.get(symbol, -1e9) < TICK_INTERVAL:
            self._held[symbol] = data
            return False
        self._held.pop(symbol, None)
        self._last_tick[symbol] = now
        self.publish("tick", {"symbol": symbol} | data)
        return True

    def flush_ticks(self) -> None:
        """Send ticks held back by the limit once it allows, so the last price of a burst always shows."""
        for symbol, data in list(self._held.items()):
            self.publish_tick(symbol, data)


# engine audit events → stream kinds
STREAM_KINDS = {
    "approval_requested": "approval_request",
    "approval_expired": "order_update",
    "order_filled": "order_update",
    "order_rejected": "order_update",
    "order_cancelled": "order_update",
    "order_acked": "order_update",
    "order_suggested": "signal",
    "order_created": "signal",
    "position_closed_by_platform": "order_update",
    "naked_position_closed": "alert",
    "reconcile_mismatch": "alert",
    "auto_paused": "alert",
    "stop_all_closed": "alert",
    "order_unknown_gave_up": "alert",
    "copy_danger": "alert",
    "copy_stopped": "alert",
    "system_check_failed": "alert",
}
