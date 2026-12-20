"""Calendar sources. No Forex Factory scraping (no API; its terms restrict reuse).

- ``Mt5CalendarFile``: reads the CSV written by the MQL5 script ``TC_CalendarExport`` (bridges/mt5). Free
  with any MT5 account; forecast history from May 2017. Values arrive ×1,000,000 with LONG_MIN = missing,
  times in trade-server time → converted to UTC with the broker's clock convention (T07).
- ``CsvCalendar``: a simple CSV the user prepares (times in UTC).
- ``FinnhubCalendar``: the user's own Finnhub key (sent in a header, never in the URL).
"""

from __future__ import annotations

import asyncio
import csv
import json
import os
import urllib.request
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from app.data.server_offsets import ServerConvention

from .events import EconomicEvent, Impact, classify_tier

LONG_MIN = -9223372036854775808
MT5_SCALE = 1_000_000

_MT5_IMPORTANCE = {0: Impact.NONE, 1: Impact.LOW, 2: Impact.MEDIUM, 3: Impact.HIGH}
# ENUM_CALENDAR_EVENT_UNIT
_MT5_UNIT = {
    0: "", 1: "%", 2: "currency", 3: "hours", 4: "jobs", 5: "rigs", 6: "USD", 7: "people", 8: "mortgages",
    9: "votes", 10: "barrels", 11: "cubic feet", 12: "positions", 13: "buildings",
}  # fmt: skip
_MT5_MULT = {0: "", 1: "K", 2: "M", 3: "B", 4: "T"}


class CalendarSource(Protocol):
    name: str

    async def events(self, start: datetime, end: datetime) -> list[EconomicEvent]: ...


def common_files_dir() -> Path:
    """MT5 'Common\\Files' folder, shared by every terminal on this PC (where the script writes).
    ``TC_MT5_FILES`` overrides it (tests use an empty folder, so the user's real calendar never leaks in)."""
    if os.environ.get("TC_MT5_FILES"):
        return Path(os.environ["TC_MT5_FILES"])
    return Path(os.environ.get("APPDATA", str(Path.home()))) / "MetaQuotes" / "Terminal" / "Common" / "Files"


def text_encoding(path: Path) -> str:
    """MT5 writes UTF-16 (with a byte-order mark) unless told otherwise; older exports may be either."""
    with path.open("rb") as f:
        head = f.read(4)
    if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "utf-16"
    return "utf-8-sig"


def mt5_value(raw: str) -> float | None:
    v = int(raw)
    return None if v == LONG_MIN else v / MT5_SCALE


class Mt5CalendarFile:
    name = "mt5_calendar"

    def __init__(self, path: Path | None = None, convention: ServerConvention | None = None) -> None:
        self.path = path or common_files_dir() / "tc_calendar.csv"
        self.convention = convention or ServerConvention("ny_close")

    @staticmethod
    def export_offset(row: dict[str, str]) -> timedelta | None:
        """MT5 shifts EVERY calendar time (past and future) by the server's offset at the moment of the
        request, not by the offset that applied on the event's date (checked on real exports: NFP shows at
        the same server hour all year). The script records server and GMT clocks at export time; their
        difference, rounded to 30 min, is the offset to remove."""
        try:
            diff = int(row.get("exported_server") or 0) - int(row.get("exported_gmt") or 0)
        except ValueError:
            return None
        if not row.get("exported_gmt") or int(row["exported_gmt"]) == 0:
            return None
        return timedelta(minutes=30 * round(diff / 1800))

    def server_to_utc(self, server_epoch: int, export_offset: timedelta | None = None) -> datetime:
        wall = datetime.fromtimestamp(server_epoch, UTC)
        if export_offset is not None:
            return wall - export_offset
        # older exports without clock columns: assume the broker's dated convention
        # find the UTC instant whose offset maps to this wall time (offset changes around DST)
        for guess in (
            wall - self.convention.offset_at(wall),
            wall - self.convention.offset_at(wall - timedelta(hours=3)),
        ):
            if guess + self.convention.offset_at(guess) == wall:
                return guess
        return wall - self.convention.offset_at(wall)

    def read(self) -> list[EconomicEvent]:
        if not self.path.exists():
            raise FileNotFoundError(
                f"{self.path} not found. In MT5 run the script 'TC_CalendarExport' (see bridges/mt5/README.md)."
            )
        out = []
        with self.path.open(encoding=text_encoding(self.path), newline="") as f:
            for r in csv.DictReader(f, delimiter="\t"):
                offset = self.export_offset(r)
                currency = r["currency"].strip()
                impact = _MT5_IMPORTANCE.get(int(r["importance"]), Impact.NONE)
                title = r["event_name"].strip()
                unit = _MT5_UNIT.get(int(r["unit"]), "")
                mult = _MT5_MULT.get(int(r["multiplier"]), "")
                out.append(
                    EconomicEvent(
                        source=self.name,
                        value_id=r["value_id"],
                        event_id=r["event_id"],
                        time_utc=self.server_to_utc(int(r["time_server"]), offset),
                        country=r["country_code"].strip(),
                        currency=currency,
                        title=title,
                        impact=impact,
                        tier=classify_tier(currency, title, impact),
                        actual=mt5_value(r["actual"]),
                        forecast=mt5_value(r["forecast"]),
                        previous=mt5_value(r["previous"]),
                        revised_previous=mt5_value(r["revised_previous"]),
                        unit=f"{mult} {unit}".strip() if mult else unit,
                        source_tz=(
                            f"MT5 server (GMT{offset.total_seconds() / 3600:+g} at export)"
                            if offset is not None
                            else f"MT5 server ({self.convention.describe()})"
                        ),
                    )
                )
        return out

    async def events(self, start: datetime, end: datetime) -> list[EconomicEvent]:
        rows = await asyncio.to_thread(self.read)
        return [e for e in rows if start <= e.time_utc < end]


class CsvCalendar:
    """Columns: time_utc (ISO 8601), country, currency, title, impact (low/medium/high), and optional
    actual, forecast, previous, revised_previous, unit, event_id, value_id."""

    name = "csv"

    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self) -> list[EconomicEvent]:
        out = []
        with self.path.open(encoding="utf-8-sig", newline="") as f:
            for i, r in enumerate(csv.DictReader(f)):
                currency = r["currency"].strip().upper()
                impact = Impact(r.get("impact", "low").strip().lower() or "low")
                title = r["title"].strip()
                t = datetime.fromisoformat(r["time_utc"].strip().replace("Z", "+00:00"))
                if t.tzinfo is None:
                    t = t.replace(tzinfo=UTC)
                out.append(
                    EconomicEvent(
                        source=self.name,
                        value_id=r.get("value_id") or f"{self.path.stem}-{i}",
                        event_id=r.get("event_id") or f"{currency}:{title}",
                        time_utc=t,
                        country=r["country"].strip().upper(),
                        currency=currency,
                        title=title,
                        impact=impact,
                        tier=classify_tier(currency, title, impact),
                        actual=_num(r.get("actual")),
                        forecast=_num(r.get("forecast")),
                        previous=_num(r.get("previous")),
                        revised_previous=_num(r.get("revised_previous")),
                        unit=(r.get("unit") or "").strip(),
                    )
                )
        return out

    async def events(self, start: datetime, end: datetime) -> list[EconomicEvent]:
        return [e for e in await asyncio.to_thread(self.read) if start <= e.time_utc < end]


def _num(v: str | None) -> float | None:
    if v is None or not v.strip():
        return None
    return float(v.strip().rstrip("%KMBkmb"))


# ---------------------------------------------------------------- Finnhub (user's key)

_COUNTRY_CCY = {
    "US": "USD", "EU": "EUR", "DE": "EUR", "FR": "EUR", "IT": "EUR", "ES": "EUR", "GB": "GBP", "UK": "GBP",
    "JP": "JPY", "CH": "CHF", "CA": "CAD", "AU": "AUD", "NZ": "NZD", "CN": "CNY", "ZA": "ZAR", "KE": "KES",
}  # fmt: skip

GetJson = Callable[[str, dict[str, str]], Awaitable[Any]]


async def _get_json(url: str, headers: dict[str, str]) -> Any:
    def get() -> Any:
        req = urllib.request.Request(url, headers={**headers, "User-Agent": "TradingCompanion/0.1"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    return await asyncio.to_thread(get)


class FinnhubCalendar:
    name = "finnhub"
    URL = "https://finnhub.io/api/v1/calendar/economic"

    def __init__(self, api_key: str, get_json: GetJson | None = None) -> None:
        self._key = api_key
        self._get = get_json or _get_json

    async def events(self, start: datetime, end: datetime) -> list[EconomicEvent]:
        url = f"{self.URL}?from={start.date().isoformat()}&to={end.date().isoformat()}"
        data = await self._get(url, {"X-Finnhub-Token": self._key})
        out = []
        for r in data.get("economicCalendar", []):
            country = str(r.get("country", "")).upper()
            currency = _COUNTRY_CCY.get(country, country)
            impact = {"low": Impact.LOW, "medium": Impact.MEDIUM, "high": Impact.HIGH}.get(
                str(r.get("impact")), Impact.NONE
            )
            title = str(r.get("event", "")).strip()
            t = datetime.strptime(r["time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
            if not start <= t < end:
                continue
            out.append(
                EconomicEvent(
                    source=self.name,
                    value_id=f"{country}:{title}:{r['time']}",
                    event_id=f"{country}:{title}",
                    time_utc=t,
                    country=country,
                    currency=currency,
                    title=title,
                    impact=impact,
                    tier=classify_tier(currency, title, impact),
                    actual=r.get("actual"),
                    forecast=r.get("estimate"),
                    previous=r.get("prev"),
                    unit=str(r.get("unit") or ""),
                )
            )
        return out


def day_range(d: date) -> tuple[datetime, datetime]:
    s = datetime(d.year, d.month, d.day, tzinfo=UTC)
    return s, s + timedelta(days=1)
