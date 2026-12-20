"""When markets are open, and FX rollover times. Uses New York time (IANA zone) so DST is handled.

The FX/metals week runs Sunday 17:00 → Friday 17:00 New York time. Daily rollover (swap) happens at
17:00 New York. Broker-specific session tables (T07) refine this later; this is the safe default.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .symbols import SymbolSpec, TradingHours

NEW_YORK = ZoneInfo("America/New_York")
ROLLOVER_LOCAL = time(17, 0)


def is_market_open(spec: SymbolSpec, ts: datetime) -> bool:
    if spec.trading_hours is TradingHours.ALWAYS:
        return True
    ny = ts.astimezone(NEW_YORK)
    wd, t = ny.weekday(), ny.time()
    if wd == 5:  # Saturday
        return False
    if wd == 4 and t >= ROLLOVER_LOCAL:  # Friday after 17:00
        return False
    return not (wd == 6 and t < ROLLOVER_LOCAL)  # Sunday before 17:00


def rollovers_between(start: datetime, end: datetime) -> Iterator[datetime]:
    """Rollover instants (UTC) r with start < r <= end."""
    if end <= start:
        return
    day = start.astimezone(NEW_YORK).date() - timedelta(days=1)
    last = end.astimezone(NEW_YORK).date()
    while day <= last:
        r = datetime.combine(day, ROLLOVER_LOCAL, tzinfo=NEW_YORK).astimezone(UTC)
        if start < r <= end:
            yield r
        day += timedelta(days=1)


def swap_multiplier(rollover_utc: datetime, triple_weekday: int) -> int:
    """Nights charged at this rollover: Mon-Fri once, the triple day three times, weekend none."""
    wd = rollover_utc.astimezone(NEW_YORK).weekday()
    if wd >= 5:
        return 0
    return 3 if wd == triple_weekday else 1


def funding_times_between(start: datetime, end: datetime, interval_hours: int) -> Iterator[datetime]:
    """Perpetual funding instants aligned to 00:00 UTC, with start < t <= end."""
    if end <= start:
        return
    step = timedelta(hours=interval_hours)
    t = start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    t = t.replace(hour=(t.hour // interval_hours) * interval_hours)
    while t <= end:
        if t > start:
            yield t
        t += step
