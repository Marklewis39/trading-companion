"""Broker server-clock detection on fixtures, including the US/EU daylight-saving mismatch weeks."""

from __future__ import annotations

from datetime import UTC, date, datetime
from functools import cache

import pandas as pd
import pytest

from app.data import ServerConvention, classify, to_utc, weekly_offsets
from app.domain import Timeframe
from tests.data.helpers import make_bars

# 2025: US clocks change 9 Mar and 2 Nov; European clocks change 30 Mar and 26 Oct.
SPRING = (datetime(2025, 2, 24, tzinfo=UTC), datetime(2025, 4, 14, tzinfo=UTC))
AUTUMN = (datetime(2025, 10, 13, tzinfo=UTC), datetime(2025, 11, 17, tzinfo=UTC))


@cache
def reference() -> pd.DataFrame:
    """True-UTC H1 series (like Dukascopy) covering both DST seasons."""
    a = make_bars(*SPRING, Timeframe.H1, fx_hours=True, seed=3, vol=0.001)
    b = make_bars(*AUTUMN, Timeframe.H1, fx_hours=True, seed=4, vol=0.001)
    return pd.concat([a, b], ignore_index=True)


def as_broker(ref: pd.DataFrame, convention: ServerConvention, price_shift: float = 0.0002) -> pd.DataFrame:
    """What this broker's MT5 would show: server wall time stored as if UTC, slightly different prices."""
    out = ref.copy()
    offsets = pd.to_timedelta([convention.offset_at(t.to_pydatetime()) for t in ref["ts_open"]])
    out["ts_open"] = ref["ts_open"] + offsets
    out["ts_close"] = ref["ts_close"] + offsets
    for c in ("open", "high", "low", "close"):
        out[c] = out[c] + price_shift
    return out


@pytest.mark.parametrize(
    "convention",
    [
        ServerConvention("ny_close"),
        ServerConvention("eu_dst"),
        ServerConvention("fixed", 2.0),
        ServerConvention("fixed", 0.0),
    ],
)
def test_detects_convention(convention: ServerConvention) -> None:
    ref = reference()
    broker = as_broker(ref, convention)
    found = classify(weekly_offsets(broker, ref))
    assert found.kind == convention.kind
    assert found.fixed_hours == convention.fixed_hours
    assert found.agreement == 1.0


@pytest.mark.parametrize(
    ("week", "ny_close", "eu_dst"),
    [
        (date(2025, 3, 10), 3.0, 2.0),  # US already on summer time, Europe not yet
        (date(2025, 3, 24), 3.0, 2.0),
        (date(2025, 3, 31), 3.0, 3.0),
        (date(2025, 10, 27), 3.0, 2.0),  # Europe back on winter time, US not yet
        (date(2025, 11, 3), 2.0, 2.0),
    ],
)
def test_mismatch_weeks(week: date, ny_close: float, eu_dst: float) -> None:
    assert detected("ny_close")[week] == ny_close
    assert detected("eu_dst")[week] == eu_dst


@cache
def detected(kind: str) -> dict[date, float]:
    ref = reference()
    return weekly_offsets(as_broker(ref, ServerConvention(kind)), ref)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "convention", [ServerConvention("ny_close"), ServerConvention("eu_dst"), ServerConvention("fixed", 2.0)]
)
def test_conversion_back_to_utc(convention: ServerConvention) -> None:
    ref = reference().copy()
    back = to_utc(as_broker(ref, convention, price_shift=0), convention)
    pd.testing.assert_series_equal(back["ts_open"], ref["ts_open"])
    pd.testing.assert_series_equal(back["ts_close"], ref["ts_close"])


def test_unknown_without_overlap() -> None:
    assert classify({}).kind == "unknown"
    with pytest.raises(ValueError, match="unknown"):
        to_utc(reference(), ServerConvention("unknown"))
