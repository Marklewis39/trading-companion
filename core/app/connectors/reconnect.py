"""Retry with exponential back-off (1 s → 60 s, jittered) for retryable connector errors.

Only ``ConnectionLost`` and ``RateLimited`` are retried. Requotes, rejections and auth failures are
never retried automatically. Retrying ``place`` is safe only because connectors are idempotent on
``client_order_id``: always retry with the SAME intent, never a new one.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
from collections.abc import Awaitable, Callable, Iterator

from .errors import ConnectionLost, ConnectorError


def backoff_delays(base: float = 1.0, cap: float = 60.0, rng: random.Random | None = None) -> Iterator[float]:
    """Yields delays: min(cap, base·2ⁿ) scaled by a random factor in [0.5, 1.0]."""
    r = rng or random.Random()
    n = 0
    while True:
        yield min(cap, base * 2**n) * r.uniform(0.5, 1.0)
        n = min(n + 1, 30)


async def call_with_reconnect[T](
    op: Callable[[], Awaitable[T]],
    reconnect: Callable[[], Awaitable[None]],
    *,
    max_attempts: int = 6,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    rng: random.Random | None = None,
) -> T:
    delays = backoff_delays(rng=rng)
    attempt = 0
    while True:
        try:
            return await op()
        except ConnectorError as e:
            attempt += 1
            if not e.retryable or attempt >= max_attempts:
                raise
            delay = next(delays)
            if e.retry_after is not None:
                delay = max(delay, e.retry_after)
            await sleep(delay)
            if isinstance(e, ConnectionLost):
                with contextlib.suppress(ConnectorError):  # a failed reconnect is counted next attempt
                    await reconnect()
