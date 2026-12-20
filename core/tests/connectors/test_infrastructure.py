from __future__ import annotations

import random

import pytest

from app.connectors import available, create
from app.connectors.errors import AuthFailed, ConnectionLost, RateLimited
from app.connectors.paper import PaperBroker
from app.connectors.reconnect import backoff_delays, call_with_reconnect
from tests.factories import eurusd


def test_backoff_grows_to_cap_with_jitter() -> None:
    gen = backoff_delays(rng=random.Random(1))
    delays = [next(gen) for _ in range(12)]
    assert 0.5 <= delays[0] <= 1.0
    assert all(30 <= d <= 60 for d in delays[7:])


async def test_retries_connection_loss_then_succeeds() -> None:
    calls, reconnects, slept = 0, 0, []

    async def op() -> str:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise ConnectionLost()
        return "ok"

    async def reconnect() -> None:
        nonlocal reconnects
        reconnects += 1

    async def sleep(d: float) -> None:
        slept.append(d)

    assert await call_with_reconnect(op, reconnect, sleep=sleep, rng=random.Random(0)) == "ok"
    assert calls == 3 and reconnects == 2 and len(slept) == 2


async def test_does_not_retry_non_retryable() -> None:
    calls = 0

    async def op() -> None:
        nonlocal calls
        calls += 1
        raise AuthFailed("bad password")

    async def noop(*_: object) -> None: ...

    with pytest.raises(AuthFailed):
        await call_with_reconnect(op, noop, sleep=noop)
    assert calls == 1


async def test_gives_up_after_max_attempts_and_respects_retry_after() -> None:
    slept: list[float] = []

    async def op() -> None:
        raise RateLimited(retry_after=5)

    async def sleep(d: float) -> None:
        slept.append(d)

    async def noop() -> None: ...

    with pytest.raises(RateLimited):
        await call_with_reconnect(op, noop, max_attempts=3, sleep=sleep)
    assert len(slept) == 2 and all(d >= 5 for d in slept)


def test_registry_creates_paper_broker() -> None:
    assert "paper" in available()
    assert isinstance(create("paper", specs=[eurusd()]), PaperBroker)
    with pytest.raises(KeyError, match=r"available: .*paper"):
        create("nope")
