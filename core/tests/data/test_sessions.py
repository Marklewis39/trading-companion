from __future__ import annotations

from datetime import UTC, date, datetime

import pandas as pd
import pytest

from app.data import active_sessions, fx_week_bounds, is_open, open_mask
from app.data.sessions import SESSIONS
from app.domain import AssetClass, SymbolSpec, TradingHours
from tests.factories import btcusdt, eurusd

LONDON = next(s for s in SESSIONS if s.name == "London")
NEW_YORK = next(s for s in SESSIONS if s.name == "New York")


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)  # type: ignore[misc]


@pytest.mark.parametrize(
    ("day", "london_open_utc", "ny_open_utc"),
    [
        ((2025, 3, 5), 8, 13),  # both on winter time
        ((2025, 3, 12), 8, 12),  # US on summer time, UK not yet (mismatch week)
        ((2025, 4, 2), 7, 12),  # both on summer time
        ((2025, 10, 29), 8, 12),  # UK back on winter time, US not yet (mismatch week)
        ((2025, 11, 5), 8, 13),  # both on winter time
    ],
)
def test_sessions_follow_local_dst(day: tuple[int, int, int], london_open_utc: int, ny_open_utc: int) -> None:
    d = date(*day)
    assert LONDON.window_on(d)[0].hour == london_open_utc
    assert NEW_YORK.window_on(d)[0].hour == ny_open_utc


def test_active_sessions_and_weekend() -> None:
    assert active_sessions(utc(2025, 3, 12, 12, 30)) == ["London", "New York"]  # overlap
    assert active_sessions(utc(2025, 3, 12, 1)) == ["Sydney", "Tokyo"]
    assert active_sessions(utc(2025, 3, 15, 12)) == []  # Saturday


@pytest.mark.parametrize(
    ("when", "opens", "closes"),
    [
        (utc(2025, 1, 8, 12), utc(2025, 1, 5, 22), utc(2025, 1, 10, 22)),  # winter: 22:00 UTC
        (utc(2025, 7, 9, 12), utc(2025, 7, 6, 21), utc(2025, 7, 11, 21)),  # summer: 21:00 UTC
        (utc(2025, 7, 12, 12), utc(2025, 7, 13, 21), utc(2025, 7, 18, 21)),  # Saturday → next week
        (utc(2025, 7, 13, 20), utc(2025, 7, 13, 21), utc(2025, 7, 18, 21)),  # Sunday before the open
    ],
)
def test_fx_week_bounds(when: datetime, opens: datetime, closes: datetime) -> None:
    assert fx_week_bounds(when) == (opens, closes)


def us30() -> SymbolSpec:
    return eurusd().model_copy(
        update={"symbol": "US30", "canonical": "US30", "asset_class": AssetClass.INDEX}
    )


def test_index_holidays_from_exchange_calendar() -> None:
    assert not is_open(us30(), utc(2026, 12, 25, 16))  # Christmas: NYSE closed
    assert is_open(us30(), utc(2026, 12, 24, 16))
    assert is_open(eurusd(), utc(2026, 12, 25, 16))  # FX trades thinly but is open
    assert is_open(btcusdt(), utc(2026, 12, 26, 12))  # Saturday, crypto never closes


def test_vector_mask_matches_scalar_check() -> None:
    idx = pd.date_range("2026-12-20", "2027-01-04", freq="37min", tz="UTC")
    for spec in (eurusd(), us30(), btcusdt()):
        mask = open_mask(spec, idx)
        expected = [is_open(spec, t.to_pydatetime()) for t in idx]
        assert mask.tolist() == expected, spec.symbol
    assert btcusdt().trading_hours is TradingHours.ALWAYS
