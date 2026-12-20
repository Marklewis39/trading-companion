"""The candle store: few and small questions, always the right candles."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.connectors.candles import CandleStore
from app.connectors.errors import RateLimited
from app.domain import Bar, Timeframe

T0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
H = timedelta(hours=1)


class Platform:
    """Hourly candles whose close is the last two digits of the hour count; the running one moves with the clock."""

    def __init__(self) -> None:
        self.now = T0
        self.asked: list[tuple[datetime, datetime]] = []
        self.refuse = 0
        self.paused: list[float] = []
        self.wrong_close = False

    async def fetch(self, symbol: str, tf: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        if self.refuse:
            self.refuse -= 1
            raise RateLimited("slow down", retry_after=6)
        self.asked.append((start, end))
        first = int(start.timestamp()) // 3600 + (start.minute > 0)
        out = []
        for h in range(first, int(end.timestamp() - 1) // 3600 + 1):
            t = datetime.fromtimestamp(h * 3600, UTC)
            done = t + H <= self.now
            c = Decimal(1 + h % 97) if done else Decimal(500 + self.now.minute)
            if self.wrong_close and t + H == self.now:
                c += 1
            out.append(Bar(ts_open=t, ts_close=t + H, open=c, high=c, low=c, close=c, complete=done))
        return out

    async def pause(self, seconds: float) -> None:
        self.paused.append(seconds)

    def store(self) -> CandleStore:
        return CandleStore(self.fetch, lambda: self.now, self.pause)


async def test_only_new_candles_are_asked_for_and_the_answer_is_the_same() -> None:
    p = Platform()
    s = p.store()
    start = T0 - 100 * H
    for minutes in (0, 0, 10, 50, 60, 61, 300):
        p.now = T0 + timedelta(minutes=minutes)
        got = await s.get("X", Timeframe.H1, start, p.now)
        assert got == await Platform.fetch(_twin(p), "X", Timeframe.H1, start, p.now)
    big, *small = p.asked
    assert (
        big[0] == start and all(b - a < 8 * H for a, b in small) and len(small) == 5
    )  # the repeat asked nothing


def _twin(p: Platform) -> Platform:
    t = Platform()
    t.now = p.now
    return t


async def test_older_candles_are_added_in_front() -> None:
    p = Platform()
    s = p.store()
    await s.get("X", Timeframe.H1, T0 - 10 * H, T0)
    got = await s.get("X", Timeframe.H1, T0 - 30 * H, T0)
    assert len(got) == 30 and p.asked[1] == (T0 - 30 * H, T0 - 10 * H)
    assert len(await s.get("X", Timeframe.H1, T0 - 5 * H, T0 - 2 * H)) == 3 and len(p.asked) == 2


async def test_a_corrected_last_candle_is_picked_up() -> None:
    p = Platform()
    s = p.store()
    p.wrong_close = True
    first = await s.get("X", Timeframe.H1, T0 - 10 * H, T0)
    p.wrong_close, p.now = False, T0 + timedelta(minutes=1)
    second = await s.get("X", Timeframe.H1, T0 - 10 * H, p.now)
    assert second[9].ts_open == first[9].ts_open and second[9].close == first[9].close - 1


async def test_it_waits_when_asked_to_slow_down() -> None:
    p = Platform()
    p.refuse = 2
    assert len(await p.store().get("X", Timeframe.H1, T0 - 10 * H, T0)) == 10 and p.paused == [6, 6]


async def test_bulk_downloads_are_not_kept_and_old_ones_reload() -> None:
    p = Platform()
    s = p.store()
    await s.get("X", Timeframe.H1, T0 - 30_000 * H, T0)
    assert not s._kept
    await s.get("X", Timeframe.H1, T0 - 10 * H, T0)
    p.now = T0 + 25 * H
    await s.get("X", Timeframe.H1, T0 - 10 * H, p.now)
    assert p.asked[-1][0] == T0 - 10 * H
