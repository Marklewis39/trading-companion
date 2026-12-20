"""The shock detector on REAL 1-minute history from the MT5 terminal on this PC (read-only).
Run:  pytest --run-mt5 tests/news/test_shock_live.py -s

- The latest released US Non-Farm Payrolls (from the user's MT5 calendar export): a shock within one bar of the
  release on gold and EURUSD.
- 30 calm days (no high-impact event for that market): fewer than one false alarm per market per day.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.domain import Timeframe
from app.news import Calendar, Impact, Mt5CalendarFile
from app.news.shock import ShockDetector
from app.news.sources import common_files_dir
from tests.connectors.test_mt5_live import _connect

pytestmark = pytest.mark.mt5
MARKETS = ("XAUUSD", "EURUSD")


async def _symbol(c: object, canonical: str) -> str:
    for spec in await c.list_symbols():  # type: ignore[attr-defined]
        if spec.canonical == canonical:
            return str(spec.symbol)
    pytest.skip(f"{canonical} is not in Market Watch")


def _calendar() -> Calendar:
    path = common_files_dir() / "tc_calendar.csv"
    if not path.exists():
        pytest.skip("run the TC_CalendarExport script in MT5 first (bridges/mt5/README.md)")
    cal = Calendar(Mt5CalendarFile(path))
    cal.import_history(list(Mt5CalendarFile(path).read()))
    return cal


async def test_shock_on_payrolls_and_quiet_on_calm_days() -> None:
    cal = _calendar()
    now = datetime.now(UTC)
    nfp = [e for e in cal.events(now - timedelta(days=120), now)
           if e.currency == "USD" and "nonfarm payrolls" in e.title.lower() and e.actual is not None]  # fmt: skip
    if not nfp:
        pytest.skip("no released NFP in the last 120 days of the export")
    releases = sorted({e.time_utc for e in nfp})[-2:]  # the last two payrolls days
    release = releases[-1]
    c = await _connect()
    try:
        for canon in MARKETS:
            sym = await _symbol(c, canon)
            for rel in releases:
                bars = await c.get_bars(sym, Timeframe.M1, rel - timedelta(days=3), rel + timedelta(hours=2))
                assert len(bars) > 1000, f"not enough M1 history for {sym}"
                det = ShockDetector(sym)
                shocks = [s for s in (det.update(b) for b in bars) if s is not None]
                near = [s for s in shocks if abs(s.at - (rel + timedelta(minutes=1))) <= timedelta(minutes=1)]
                print(f"\n{sym} NFP {rel:%Y-%m-%d %H:%M} UTC: "
                      f"{[(s.at.strftime('%m-%d %H:%M'), round(s.z, 1), s.why) for s in shocks]}")  # fmt: skip
                assert near, f"{sym}: no shock within one bar of the payrolls release on {rel:%Y-%m-%d}"

            # 30 calm days: weekdays with no high-impact event for this market
            days: list[datetime] = []
            d = (release - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            while len(days) < 30 and d > release - timedelta(days=200):
                busy = [e for e in cal.for_symbol(sym, d - timedelta(hours=1), d + timedelta(days=1, hours=1))
                        if e.impact is Impact.HIGH]  # fmt: skip
                if d.weekday() < 5 and not busy:
                    days.append(d)
                d -= timedelta(days=1)
            alarms = 0
            for day in days:
                hist = await c.get_bars(sym, Timeframe.M1, day - timedelta(days=1), day + timedelta(days=1))
                det = ShockDetector(sym)
                for b in hist:
                    s = det.update(b)
                    if s is not None and s.at >= day:
                        alarms += 1
            print(f"{sym}: {alarms} alarms on {len(days)} calm days")
            assert len(days) >= 20 and alarms / len(days) < 1, (sym, alarms, len(days))
    finally:
        await c.disconnect()
