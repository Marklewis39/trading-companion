"""MT5 server time → UTC.

MT5 reports every timestamp in the broker's *server* wall-clock time, encoded as if it were UTC.
Most brokers (HFM, Exness, IC Markets, XM …) use the "New York close" convention: server midnight =
17:00 New York, which is GMT+2 in winter and GMT+3 during US summer time. That offset changes twice a
year, so historical bars cannot be converted with today's offset; this module models it per timestamp.
Brokers with a fixed offset are detected and handled too.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.domain.market_hours import NEW_YORK

_SEVEN_HOURS = timedelta(hours=7)
MIN_OFFSET, MAX_OFFSET = timedelta(hours=-12), timedelta(hours=14)  # time zones that exist
_CANDIDATES = (timedelta(hours=2), timedelta(hours=3))


def ny_close_offset(utc: datetime) -> timedelta:
    """Server offset under the New York close convention at the given UTC instant."""
    off = utc.astimezone(NEW_YORK).utcoffset()
    assert off is not None
    return off + _SEVEN_HOURS


class ServerClock:
    def __init__(self, fixed_offset: timedelta | None = None, *, verified: bool = False) -> None:
        self.fixed_offset = fixed_offset
        self.verified = verified  # False: offset assumed (no fresh tick to measure it)

    @property
    def mode(self) -> str:
        return "ny_close" if self.fixed_offset is None else "fixed"

    def offset_at(self, utc: datetime) -> timedelta:
        return self.fixed_offset if self.fixed_offset is not None else ny_close_offset(utc)

    def to_utc(self, server_epoch: float) -> datetime:
        wall = datetime.fromtimestamp(server_epoch, UTC)
        if self.fixed_offset is not None:
            return wall - self.fixed_offset
        for off in _CANDIDATES:
            candidate = wall - off
            if ny_close_offset(candidate) == off:
                return candidate
        return wall - _CANDIDATES[0]  # wall time inside the spring-forward gap (market closed)

    def to_server_epoch(self, utc: datetime) -> int:
        return int((utc.astimezone(UTC) + self.offset_at(utc)).timestamp())

    @classmethod
    def detect(cls, latest_server_epoch: float | None, utc_now: datetime) -> ServerClock:
        """Measure the offset from the newest tick. Stale ticks (weekend) fall back to New York close."""
        if latest_server_epoch is None:
            return cls()
        diff = latest_server_epoch - utc_now.timestamp()
        rounded = round(diff / 1800) * 1800
        if abs(diff - rounded) > 120:
            return cls()
        off = timedelta(seconds=rounded)
        if not MIN_OFFSET <= off <= MAX_OFFSET:
            return cls()  # not a time zone: an old tick whose age happens to be a whole number of half hours
        if off == ny_close_offset(utc_now):
            return cls(verified=True)
        return cls(off, verified=True)

    def __repr__(self) -> str:
        detail = "" if self.fixed_offset is None else f" {self.fixed_offset}"
        return f"ServerClock({self.mode}{detail}, verified={self.verified})"
