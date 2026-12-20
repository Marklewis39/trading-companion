"""Market data primitives: timeframes, bars and quotes. All timestamps are timezone-aware UTC."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from pydantic import AwareDatetime, Field, field_validator, model_validator

from .base import DomainModel


class Timeframe(StrEnum):
    M1 = "M1"
    M5 = "M5"
    M15 = "M15"
    M30 = "M30"
    H1 = "H1"
    H4 = "H4"
    D1 = "D1"
    W1 = "W1"

    @property
    def seconds(self) -> int:
        return _TF_SECONDS[self]

    @property
    def delta(self) -> timedelta:
        return timedelta(seconds=self.seconds)


_TF_SECONDS = {
    Timeframe.M1: 60,
    Timeframe.M5: 300,
    Timeframe.M15: 900,
    Timeframe.M30: 1800,
    Timeframe.H1: 3600,
    Timeframe.H4: 14400,
    Timeframe.D1: 86400,
    Timeframe.W1: 604800,
}


def _to_utc(v: datetime) -> datetime:
    if v.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware (UTC)")
    return v.astimezone(UTC)


class Bar(DomainModel):
    """One OHLC bar. Prices are BID unless the source says otherwise; ``spread`` is in price units."""

    ts_open: AwareDatetime
    ts_close: AwareDatetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    tick_volume: int = Field(default=0, ge=0)
    real_volume: Decimal | None = None
    spread: Decimal | None = Field(default=None, ge=0)
    complete: bool = True

    _utc = field_validator("ts_open", "ts_close")(_to_utc)

    @model_validator(mode="after")
    def _check(self) -> Bar:
        if not (self.low <= min(self.open, self.close) and self.high >= max(self.open, self.close)):
            raise ValueError("bar violates low <= open,close <= high")
        if self.low <= 0:
            raise ValueError("prices must be positive")
        if self.ts_close <= self.ts_open:
            raise ValueError("ts_close must be after ts_open")
        return self


class Quote(DomainModel):
    """Best bid/ask at a moment in time."""

    symbol: str
    ts: AwareDatetime
    bid: Decimal = Field(gt=0)
    ask: Decimal = Field(gt=0)

    _utc = field_validator("ts")(_to_utc)

    @model_validator(mode="after")
    def _check(self) -> Quote:
        if self.ask < self.bid:
            raise ValueError("ask must be >= bid")
        return self

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid

    @property
    def mid(self) -> Decimal:
        return (self.ask + self.bid) / 2
