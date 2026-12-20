from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.data.live import SpreadTracker
from app.data.server_offsets import ServerConvention
from app.news import (
    Calendar,
    CsvCalendar,
    EconomicEvent,
    EventRiskFilter,
    FinnhubCalendar,
    Impact,
    InstrumentMap,
    Mt5CalendarFile,
    Tier,
    WindowSettings,
    classify_tier,
    describe_surprise,
    with_surprises,
)
from app.news.sources import LONG_MIN
from tests.factories import btcusdt, eurusd, xauusd


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)  # type: ignore[misc]


def ev(
    title: str,
    t: datetime,
    *,
    currency: str = "USD",
    country: str = "US",
    impact: Impact = Impact.HIGH,
    **kw: Any,
) -> EconomicEvent:
    return EconomicEvent(
        source="test",
        value_id=kw.pop("value_id", f"{title}-{t.isoformat()}"),
        event_id=kw.pop("event_id", title),
        time_utc=t,
        country=country,
        currency=currency,
        title=title,
        impact=impact,
        tier=classify_tier(currency, title, impact),
        **kw,
    )


class ListSource:
    name = "test"

    def __init__(self, events: list[EconomicEvent]) -> None:
        self.items = events
        self.fail = False

    async def events(self, start: datetime, end: datetime) -> list[EconomicEvent]:
        if self.fail:
            raise ConnectionError("offline")
        return [e for e in self.items if start <= e.time_utc < end]


async def calendar_with(events: list[EconomicEvent], now: datetime) -> Calendar:
    cal = Calendar(ListSource(events), now=lambda: now)
    assert await cal.refresh() is None
    return cal


# ---------------------------------------------------------------- tiers and windows


def test_tier_classification() -> None:
    assert classify_tier("USD", "CPI m/m", Impact.HIGH) is Tier.ONE
    assert classify_tier("USD", "Nonfarm Payrolls", Impact.HIGH) is Tier.ONE
    assert classify_tier("USD", "FOMC Press Conference", Impact.HIGH) is Tier.ONE
    assert classify_tier("EUR", "ECB Interest Rate Decision", Impact.HIGH) is Tier.ONE
    assert classify_tier("USD", "ISM Manufacturing PMI", Impact.HIGH) is Tier.TWO
    assert classify_tier("EUR", "CPI m/m", Impact.MEDIUM) is Tier.THREE  # US CPI is Tier 1, not every CPI


async def test_cpi_blocks_gold_twenty_minutes_before() -> None:
    """Acceptance: CPI at 13:30 UTC → an XAUUSD entry at 13:10 is rejected with 'US CPI in 20 min'."""
    now = utc(2025, 3, 12, 13, 10)
    cal = await calendar_with([ev("CPI m/m", utc(2025, 3, 12, 13, 30))], now)
    f = EventRiskFilter(cal)
    d = f.is_blocked("XAUUSD", now)
    assert d.blocked and d.reason == "US CPI in 20 min" and d.until == utc(2025, 3, 12, 14, 0)
    assert f.is_blocked("XAUUSD", utc(2025, 3, 12, 12, 59)).blocked is False
    after = f.is_blocked("XAUUSD", utc(2025, 3, 12, 13, 45))
    assert after.blocked and "15 min ago" in after.reason
    assert not f.is_blocked("XAUUSD", utc(2025, 3, 12, 14, 0)).blocked
    assert not f.is_blocked("EURJPY", now).blocked  # USD event, pair without USD


async def test_fomc_press_conference_blocks_for_an_hour() -> None:
    t = utc(2025, 6, 18, 18, 30)
    cal = await calendar_with([ev("FOMC Press Conference", t)], t)
    f = EventRiskFilter(cal)
    assert f.is_blocked("US500", t + timedelta(minutes=55)).blocked
    assert not f.is_blocked("US500", t + timedelta(minutes=61)).blocked


async def test_other_high_impact_uses_fifteen_minutes_and_low_impact_never_blocks() -> None:
    t = utc(2025, 6, 2, 14, 0)
    cal = await calendar_with(
        [ev("ISM Manufacturing PMI", t), ev("Redbook y/y", t + timedelta(hours=1), impact=Impact.LOW)], t
    )
    f = EventRiskFilter(cal)
    assert f.is_blocked("EURUSD", t - timedelta(minutes=14)).blocked
    assert not f.is_blocked("EURUSD", t - timedelta(minutes=16)).blocked
    assert not f.is_blocked("EURUSD", t + timedelta(minutes=59)).blocked


async def test_event_sensitive_strategy_paused_two_hours() -> None:
    t = utc(2025, 6, 6, 12, 30)
    cal = await calendar_with([ev("Nonfarm Payrolls", t)], t)
    f = EventRiskFilter(cal, event_sensitive={"breakout-1"})
    d = f.is_blocked("EURUSD", t - timedelta(minutes=90), strategy_id="breakout-1")
    assert d.blocked and "breakout-1" in d.reason
    assert not f.is_blocked("EURUSD", t - timedelta(minutes=90), strategy_id="trend-2").blocked


# ---------------------------------------------------------------- backstops and fail-safe


def tracker(spread: str = "0.0001") -> SpreadTracker:
    s = SpreadTracker()
    for _ in range(100):
        s.add("EURUSD", Decimal(spread))
        s.add("BTC/USDT", Decimal("0.5"))
    return s


def test_spread_backstop_works_without_a_calendar() -> None:
    f = EventRiskFilter(None, tracker(), WindowSettings(require_calendar_for_fx_metals=False))
    d = f.is_blocked("EURUSD", utc(2025, 6, 2, 9), spread=Decimal("0.0004"))
    assert d.blocked and "spread" in d.reason
    assert not f.is_blocked("EURUSD", utc(2025, 6, 2, 9), spread=Decimal("0.0002")).blocked


def test_no_calendar_fails_closed_for_fx_not_crypto() -> None:
    f = EventRiskFilter(None, tracker(), specs=lambda s: {"BTC/USDT": btcusdt(), "EURUSD": eurusd()}.get(s))
    d = f.is_blocked("EURUSD", utc(2025, 6, 2, 9))
    assert d.blocked and "calendar" in d.reason.lower()
    assert not f.is_blocked("BTC/USDT", utc(2025, 6, 2, 9), spread=Decimal("0.5")).blocked
    assert f.is_blocked(
        "BTC/USDT", utc(2025, 6, 2, 9), spread=Decimal("2")
    ).blocked  # spread backstop still on
    assert f.calendar_warning() == "News calendar unavailable — check for events yourself."


async def test_stale_calendar_and_outage() -> None:
    clock = [utc(2025, 6, 2, 9)]
    src = ListSource([ev("Nonfarm Payrolls", utc(2025, 6, 6, 12, 30))])
    cal = Calendar(src, now=lambda: clock[0])
    await cal.refresh()
    f = EventRiskFilter(cal)
    assert not f.is_blocked("EURUSD", clock[0]).blocked
    src.fail = True
    clock[0] += timedelta(hours=25)
    assert "failed" in (await cal.refresh() or "")
    assert len(cal.events(utc(2025, 6, 1), utc(2025, 6, 10))) == 1  # old data kept
    assert f.is_blocked("EURUSD", clock[0]).blocked  # but too old to trust


# ---------------------------------------------------------------- surprises


def history(title: str, actual_minus_forecast: list[float], start: datetime) -> list[EconomicEvent]:
    return [
        ev(title, start + timedelta(days=30 * i), actual=100 + d, forecast=100.0, value_id=f"{title}{i}")
        for i, d in enumerate(actual_minus_forecast)
    ]


@pytest.mark.parametrize(
    ("title", "surprise", "sign"),
    [
        ("Nonfarm Payrolls", +50.0, 1),  # more jobs: good for USD
        ("Unemployment Rate", +0.2, -1),  # more unemployed: bad for USD
        ("CPI m/m", +0.2, 1),  # hotter inflation: higher rates, USD-positive
        ("Fed Interest Rate Decision", +0.25, 1),  # surprise hike: USD-positive
        ("Initial Jobless Claims", +20.0, -1),
    ],
)
def test_z_surprise_sign_convention(title: str, surprise: float, sign: int) -> None:
    past = history(title, [1, -1, 2, -2, 1, -1, 0.5, -0.5, 1, -1], utc(2023, 1, 1))
    latest = ev(title, utc(2024, 1, 1), actual=100 + surprise, forecast=100.0, value_id="latest")
    scored = with_surprises([*past, latest])
    z = scored[-1].z_surprise
    assert z is not None and (z > 0) == (sign > 0)
    assert scored[0].z_surprise is None  # not enough history yet


def test_z_surprise_uses_only_earlier_releases() -> None:
    base = history("Nonfarm Payrolls", [1, -1, 2, -2, 1, -1, 0.5, -0.5, 1, -1], utc(2023, 1, 1))
    with_future = [
        *base,
        ev("Nonfarm Payrolls", utc(2030, 1, 1), actual=1000.0, forecast=100.0, value_id="huge"),
    ]
    assert with_surprises(base)[-1].z_surprise == with_surprises(with_future)[-2].z_surprise


def test_surprise_in_words() -> None:
    e = ev("CPI y/y", utc(2025, 3, 12, 12, 30), actual=3.4, forecast=3.2, unit="%")
    assert describe_surprise(e) == "US CPI 3.4% vs 3.2% expected: hotter than forecast (usually USD-positive)"
    u = ev("Unemployment Rate", utc(2025, 3, 7, 13, 30), actual=4.3, forecast=4.1, unit="%")
    assert "usually USD-negative" in (describe_surprise(u) or "")


# ---------------------------------------------------------------- store behaviour


async def test_revisions_delays_and_cancellations() -> None:
    now = utc(2025, 6, 2, 9)
    nfp = ev("Nonfarm Payrolls", utc(2025, 6, 6, 12, 30), value_id="v1")
    pmi = ev("ISM Services PMI", utc(2025, 6, 4, 14), value_id="v2")
    src = ListSource([nfp, pmi])
    cal = Calendar(src, now=lambda: now)
    await cal.refresh()
    delayed = nfp.model_copy(update={"time_utc": utc(2025, 6, 13, 12, 30)})  # e.g. government shutdown
    src.items = [delayed]  # PMI cancelled
    await cal.refresh()
    stored = cal.events(utc(2025, 6, 1), utc(2025, 6, 20))
    assert [e.value_id for e in stored] == ["v1"] and stored[0].time_utc == utc(2025, 6, 13, 12, 30)


async def test_upcoming_events_for_a_symbol() -> None:
    now = utc(2025, 6, 2, 9)
    items = [
        ev("Nonfarm Payrolls", utc(2025, 6, 6, 12, 30)),
        ev("ECB Interest Rate Decision", utc(2025, 6, 5, 12, 15), currency="EUR", country="EU"),
        ev("BoJ Interest Rate Decision", utc(2025, 6, 4, 3), currency="JPY", country="JP"),
        ev("Redbook y/y", utc(2025, 6, 3, 12, 55), impact=Impact.LOW),
        ev("Nonfarm Payrolls", utc(2025, 6, 6, 12, 30), value_id="listed twice"),
        ev("Nonfarm Payrolls", utc(2025, 7, 3, 12, 30), value_id="later"),  # beyond 7 days
    ]
    cal = await calendar_with(items, now)
    assert [e.title for e in cal.upcoming("EURUSD")] == ["ECB Interest Rate Decision", "Nonfarm Payrolls"]
    assert [e.title for e in cal.upcoming("BTC/USDT")] == ["Nonfarm Payrolls"]


def test_instrument_mapping() -> None:
    m = InstrumentMap()
    assert m.affects("USD", "XAUUSD.m") and m.affects("USD", "US30") and m.affects("USD", "BTC/USDT:USDT")
    assert m.affects("EUR", "GER40") and m.affects("EUR", "EURUSD") and not m.affects("EUR", "USDJPY")
    assert not InstrumentMap(crypto_follows_usd=False).affects("USD", "BTC/USDT")


async def test_weekend_warning_and_pre_event_flatten() -> None:
    t = utc(2025, 6, 6, 12, 26)
    cal = await calendar_with([ev("Nonfarm Payrolls", utc(2025, 6, 6, 12, 30))], t)
    f = EventRiskFilter(cal, settings=WindowSettings(flatten_before_tier1=timedelta(minutes=5)))
    flat = f.flatten_due("EURUSD", t)
    assert flat is not None and flat.title == "Nonfarm Payrolls"
    assert f.flatten_due("EURUSD", t - timedelta(minutes=10)) is None
    assert "weekend" in (f.weekend_warning(xauusd(), utc(2025, 6, 6, 19)) or "")  # Friday, close at 21:00 UTC
    assert f.weekend_warning(xauusd(), utc(2025, 6, 4, 19)) is None
    assert f.weekend_warning(btcusdt(), utc(2025, 6, 6, 19)) is None


# ---------------------------------------------------------------- sources


def write_mt5_export(path: Path, rows: list[dict[str, Any]]) -> None:
    head = (
        "value_id\tevent_id\ttime_server\tperiod\trevision\tactual\tforecast\tprevious\trevised_previous\t"
        "impact_type\tcountry_code\tcurrency\tevent_name\timportance\tunit\tmultiplier\tdigits\texported_server\texported_gmt\n"
    )
    lines = [head]
    for r in rows:
        lines.append(
            "\t".join(
                str(x)
                for x in [
                    r["id"], 840030016, r["server"], 0, 0, r["actual"], r["forecast"], r["previous"], LONG_MIN, 0,
                    "US", "USD", r["name"], 3, r.get("unit", 1), 0, 1, r.get("exp_server", 0), r.get("exp_gmt", 0),
                ]
            )
            + "\n"
        )  # fmt: skip
    path.write_text("".join(lines), encoding="utf-8")


def test_mt5_export_round_trip_across_dst(tmp_path: Path) -> None:
    """Acceptance: values ÷ 1,000,000, LONG_MIN → missing, server time → UTC across the March DST change."""
    p = tmp_path / "tc_calendar.csv"
    write_mt5_export(
        p,
        [
            # NFP Fri 7 Mar 2025 13:30 UTC; broker on GMT+2 (US winter) shows 15:30
            {"id": 1, "server": int(datetime(2025, 3, 7, 15, 30, tzinfo=UTC).timestamp()), "actual": 151_000_000,
             "forecast": 160_000_000, "previous": 125_000_000, "name": "Nonfarm Payrolls", "unit": 4},
            # CPI Wed 12 Mar 2025 12:30 UTC; US now on summer time, broker GMT+3 shows 15:30
            {"id": 2, "server": int(datetime(2025, 3, 12, 15, 30, tzinfo=UTC).timestamp()), "actual": LONG_MIN,
             "forecast": 300_000, "previous": 500_000, "name": "CPI m/m"},
        ],
    )  # fmt: skip
    events = Mt5CalendarFile(p, ServerConvention("ny_close")).read()
    nfp, cpi = events
    assert nfp.time_utc == utc(2025, 3, 7, 13, 30) and cpi.time_utc == utc(2025, 3, 12, 12, 30)
    assert nfp.actual == 151.0 and nfp.forecast == 160.0 and nfp.revised_previous is None
    assert cpi.actual is None and cpi.forecast == 0.3 and cpi.unit == "%"
    assert cpi.tier is Tier.ONE and nfp.unit == "jobs"


def test_csv_import(tmp_path: Path) -> None:
    p = tmp_path / "cal.csv"
    p.write_text(
        "time_utc,country,currency,title,impact,actual,forecast,previous\n"
        "2025-06-06T12:30:00Z,US,USD,Nonfarm Payrolls,high,139K,126K,147K\n"
        "2025-06-05T12:15:00,EU,EUR,ECB Interest Rate Decision,high,2.15%,2.15%,2.40%\n"
    )
    a, b = CsvCalendar(p).read()
    assert a.time_utc == utc(2025, 6, 6, 12, 30) and a.actual == 139.0 and a.tier is Tier.ONE
    assert b.time_utc == utc(2025, 6, 5, 12, 15) and b.previous == 2.4


async def test_finnhub_key_goes_in_a_header_not_the_url() -> None:
    seen: dict[str, Any] = {}

    async def fake(url: str, headers: dict[str, str]) -> Any:
        seen["url"], seen["headers"] = url, headers
        return {
            "economicCalendar": [
                {"actual": None, "country": "US", "estimate": 0.3, "event": "CPI MoM", "impact": "high",
                 "prev": 0.5, "time": "2025-03-12 12:30:00", "unit": "%"},
            ]
        }  # fmt: skip

    events = await FinnhubCalendar("secret-key", fake).events(utc(2025, 3, 10), utc(2025, 3, 15))
    assert "secret-key" not in seen["url"] and seen["headers"] == {"X-Finnhub-Token": "secret-key"}
    assert events[0].currency == "USD" and events[0].time_utc == utc(2025, 3, 12, 12, 30)


def test_mt5_export_in_utf16(tmp_path: Path) -> None:
    p = tmp_path / "tc_calendar.csv"
    write_mt5_export(
        p,
        [{"id": 1, "server": int(datetime(2025, 3, 7, 15, 30, tzinfo=UTC).timestamp()), "actual": 151_000_000,
          "forecast": 160_000_000, "previous": 125_000_000, "name": "Nonfarm Payrolls", "unit": 4}],
    )  # fmt: skip
    p.write_text(p.read_text(encoding="utf-8"), encoding="utf-16")  # MT5's default text format
    (nfp,) = Mt5CalendarFile(p).read()
    assert nfp.actual == 151.0


def test_mt5_export_uses_the_offset_at_export_time(tmp_path: Path) -> None:
    """Real MT5 behaviour: exported in December (server GMT+2), a JULY release is still shown at +2,
    not at the summer +3. NFP 4 Jul 2025 12:30 UTC appears as 14:30 server time."""
    p = tmp_path / "tc_calendar.csv"
    gmt = int(datetime(2025, 12, 13, 11, 0, tzinfo=UTC).timestamp())
    write_mt5_export(
        p,
        [{"id": 1, "server": int(datetime(2025, 7, 3, 14, 30, tzinfo=UTC).timestamp()), "actual": 147_000_000,
          "forecast": 110_000_000, "previous": 144_000_000, "name": "Nonfarm Payrolls", "unit": 4,
          "exp_server": gmt + 7200 + 7, "exp_gmt": gmt}],
    )  # fmt: skip
    (nfp,) = Mt5CalendarFile(p).read()
    assert nfp.time_utc == utc(2025, 7, 3, 12, 30)
    assert nfp.source_tz == "MT5 server (GMT+2 at export)"
