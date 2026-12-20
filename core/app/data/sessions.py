"""Trading sessions defined by TIME ZONE (zoneinfo), never by fixed UTC hours, so DST is always right.

- Sydney 07:00–16:00, Tokyo 09:00–18:00, London 08:00–17:00, New York 08:00–17:00, each in local time.
- The FX week runs Sunday 17:00 → Friday 17:00 New York (≈ Sun 21:00/22:00 UTC → Fri 21:00/22:00 UTC).
- Stock-index and stock holidays come from ``exchange_calendars`` when it is installed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from app.domain import SymbolSpec, TradingHours
from app.domain.market_hours import NEW_YORK, ROLLOVER_LOCAL, is_market_open


@dataclass(frozen=True)
class Session:
    name: str
    zone: ZoneInfo
    start: time
    end: time

    def contains(self, ts: datetime) -> bool:
        local = ts.astimezone(self.zone)
        return local.weekday() < 5 and self.start <= local.time() < self.end

    def window_on(self, day: date) -> tuple[datetime, datetime]:
        """The session's (start, end) in UTC on a local calendar day."""
        s = datetime.combine(day, self.start, tzinfo=self.zone).astimezone(UTC)
        e = datetime.combine(day, self.end, tzinfo=self.zone).astimezone(UTC)
        return s, e


SESSIONS: tuple[Session, ...] = (
    Session("Sydney", ZoneInfo("Australia/Sydney"), time(7), time(16)),
    Session("Tokyo", ZoneInfo("Asia/Tokyo"), time(9), time(18)),
    Session("London", ZoneInfo("Europe/London"), time(8), time(17)),
    Session("New York", NEW_YORK, time(8), time(17)),
)


def active_sessions(ts: datetime) -> list[str]:
    """Names of the sessions open at ``ts``; empty when the FX market is closed for the weekend."""
    ny = ts.astimezone(NEW_YORK)
    if _fx_weekend(ny):
        return []
    return [s.name for s in SESSIONS if s.contains(ts)]


def _fx_weekend(ny: datetime) -> bool:
    wd, t = ny.weekday(), ny.time()
    return wd == 5 or (wd == 4 and t >= ROLLOVER_LOCAL) or (wd == 6 and t < ROLLOVER_LOCAL)


def fx_week_bounds(ts: datetime) -> tuple[datetime, datetime]:
    """(open, close) in UTC of the FX week containing ``ts`` (or the next one, if it is the weekend)."""
    ny = ts.astimezone(NEW_YORK)
    days_since_sunday = (ny.weekday() + 1) % 7
    sunday = ny.date() - timedelta(days=days_since_sunday)
    if _fx_weekend(ny) and ny.weekday() != 6:  # Friday evening or Saturday: the coming week
        sunday += timedelta(days=7)
    opens = datetime.combine(sunday, ROLLOVER_LOCAL, tzinfo=NEW_YORK)
    closes = datetime.combine(sunday + timedelta(days=5), ROLLOVER_LOCAL, tzinfo=NEW_YORK)
    return opens.astimezone(UTC), closes.astimezone(UTC)


# ---------------------------------------------------------------- holidays (stocks / indices)

EXCHANGE_FOR_INDEX = {
    "US30": "XNYS",
    "NAS100": "XNYS",
    "US500": "XNYS",
    "GER40": "XFRA",
    "UK100": "XLON",
    "JP225": "XTKS",
    "AUS200": "XASX",
}


@cache
def _calendar(code: str) -> Any | None:
    try:
        import exchange_calendars as xc
    except ImportError:  # optional dependency
        return None
    return xc.get_calendar(code)


def exchange_open_on(exchange: str, day: date) -> bool | None:
    """True/False from the exchange's holiday calendar; None when the calendar is unavailable."""
    cal = _calendar(exchange)
    if cal is None:
        return None
    if not (cal.first_session.date() <= day <= cal.last_session.date()):
        return None
    return bool(cal.is_session(day.isoformat()))


def is_open(spec: SymbolSpec, ts: datetime) -> bool:
    """Best available answer to "should this symbol be trading now?" (broker hours, then holidays)."""
    if spec.trading_hours is TradingHours.ALWAYS:
        return True
    if not is_market_open(spec, ts):
        return False
    exchange = EXCHANGE_FOR_INDEX.get(spec.canonical)
    cal = _calendar(exchange) if exchange else None
    if exchange is None or cal is None:
        return True
    local_day = ts.astimezone(ZoneInfo(str(cal.tz))).date()
    return exchange_open_on(exchange, local_day) is not False


def fx_open_mask(idx: pd.DatetimeIndex) -> np.ndarray[Any, np.dtype[np.bool_]]:
    """Vectorised FX-week check: False from Friday 17:00 to Sunday 17:00 New York."""
    ny = idx.tz_convert("America/New_York")
    wd = np.asarray(ny.day_of_week)
    minutes = np.asarray(ny.hour) * 60 + np.asarray(ny.minute)
    rollover = ROLLOVER_LOCAL.hour * 60 + ROLLOVER_LOCAL.minute
    closed = (wd == 5) | ((wd == 4) & (minutes >= rollover)) | ((wd == 6) & (minutes < rollover))
    return ~closed


def open_mask(spec: SymbolSpec, idx: pd.DatetimeIndex) -> np.ndarray[Any, np.dtype[np.bool_]]:
    """Vectorised ``is_open`` for many instants (gap detection over years of minute bars)."""
    if spec.trading_hours is TradingHours.ALWAYS:
        return np.ones(len(idx), dtype=bool)
    mask = fx_open_mask(idx)
    exchange = EXCHANGE_FOR_INDEX.get(spec.canonical)
    cal = _calendar(exchange) if exchange else None
    if cal is not None and len(idx):
        local_days = idx.tz_convert(str(cal.tz)).normalize().tz_localize(None)
        sessions = pd.DatetimeIndex(cal.sessions).tz_localize(None)
        in_range = (local_days >= sessions[0]) & (local_days <= sessions[-1])
        mask &= ~in_range | np.asarray(local_days.isin(sessions))
    return mask
