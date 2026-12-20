"""Remembers candles that were already downloaded, for platforms that limit how often they can be asked.

Finished candles do not change, so only the newest ones are asked for again: at once when a new candle starts, and
otherwise every few seconds (short timeframes) up to a minute (daily). A platform that says "too many questions" gets
a short pause and the question once more.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.domain import Bar, Timeframe

from .errors import RateLimited

Fetch = Callable[[str, Timeframe, datetime, datetime], Awaitable[list[Bar]]]
BIG = 20_000  # candles: a bulk download is passed through, not kept in memory
MAX_AGE = timedelta(hours=24)  # then everything is loaded again (share splits change old prices)


@dataclass
class _Kept:
    since: datetime
    until: datetime  # covered up to here, which is also when the newest candle was read
    loaded: datetime
    bars: list[Bar]


class CandleStore:
    def __init__(
        self,
        fetch: Fetch,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self._fetch, self._now, self._sleep = fetch, now, sleep
        self._kept: dict[tuple[str, Timeframe], _Kept] = {}
        self._locks: defaultdict[tuple[str, Timeframe], asyncio.Lock] = defaultdict(asyncio.Lock)

    async def _load(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        for _ in range(3):
            try:
                return await self._fetch(symbol, tf, start, end)
            except RateLimited as e:
                await self._sleep(min(e.retry_after or 5, 10))
        return await self._fetch(symbol, tf, start, end)

    async def get(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        now = self._now()
        end = min(end, now + timedelta(seconds=1))  # with the candle that starts at this very moment
        if start >= end:
            return []
        if (end - start) / tf.delta > BIG:
            return await self._load(symbol, tf, start, end)
        key = (symbol, tf)
        async with self._locks[key]:
            k = self._kept.get(key)
            if k is None or now - k.loaded > MAX_AGE or (now - min(k.since, start)) / tf.delta > BIG:
                k = _Kept(start, end, now, await self._load(symbol, tf, start, end))
            else:
                if start < k.since:
                    older = await self._load(symbol, tf, start, k.since)
                    k.bars = [b for b in older if b.ts_open < k.since] + k.bars
                    k.since = start
                if end > k.until and not self._fresh(k, tf, end):
                    # the last finished candle is read once more: some platforms correct it just after its close
                    again = k.bars[-2].ts_open if len(k.bars) > 1 else k.since
                    newest = await self._load(symbol, tf, again, end)
                    k.bars = [b for b in k.bars if b.ts_open < again] + newest
                    k.until = end
            self._kept[key] = k
            return [b for b in k.bars if start <= b.ts_open < end]

    @staticmethod
    def _fresh(k: _Kept, tf: Timeframe, end: datetime) -> bool:
        step = tf.seconds
        same_candle = int(k.until.timestamp()) // step == int(end.timestamp()) // step
        return same_candle and (end - k.until).total_seconds() < min(60, max(1, step / 200))
