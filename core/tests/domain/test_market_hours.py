from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.domain.market_hours import (
    funding_times_between,
    is_market_open,
    rollovers_between,
    swap_multiplier,
)
from tests.factories import btcusdt, eurusd


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)  # type: ignore[misc]


def test_fx_week_boundaries_in_winter() -> None:
    fx = eurusd()
    assert is_market_open(fx, utc(2026, 12, 8, 10))  # Tuesday
    assert is_market_open(fx, utc(2026, 12, 11, 21, 59))  # Friday 16:59 New York
    assert not is_market_open(fx, utc(2026, 12, 11, 22, 0))  # Friday 17:00 New York
    assert not is_market_open(fx, utc(2026, 12, 12, 12))  # Saturday
    assert not is_market_open(fx, utc(2026, 12, 13, 21, 59))  # Sunday 16:59 New York
    assert is_market_open(fx, utc(2026, 12, 13, 22, 0))  # Sunday 17:00 New York


def test_summer_time_shifts_the_open_by_an_hour() -> None:
    assert is_market_open(eurusd(), utc(2026, 7, 12, 21, 0))  # Sunday 17:00 EDT


def test_crypto_never_closes() -> None:
    assert is_market_open(btcusdt(), utc(2026, 12, 12, 12))


def test_one_week_has_five_rollovers_and_one_triple() -> None:
    start = utc(2026, 12, 6)  # Sunday
    rolls = list(rollovers_between(start, start + timedelta(days=7)))
    nights = [swap_multiplier(r, triple_weekday=2) for r in rolls]
    assert sum(1 for n in nights if n) == 5
    assert sum(nights) == 7
    assert all(r.hour == 22 for r in rolls)  # 17:00 New York in winter


def test_funding_times_every_eight_hours() -> None:
    times = list(funding_times_between(utc(2026, 12, 9, 7), utc(2026, 12, 10, 0), 8))
    assert [t.hour for t in times] == [8, 16, 0]
