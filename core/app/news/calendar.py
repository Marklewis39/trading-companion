"""Calendar store (SQLite) and the calendar service: refresh from a source, keep revisions, answer
"what is coming up for this symbol?". One source per history: consensus numbers differ between vendors, so
sources are never mixed for the same event series."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .events import EconomicEvent, Tier, with_surprises
from .mapping import InstrumentMap
from .sources import CalendarSource

_SCHEMA = """
create table if not exists events (
    source text not null,
    value_id text not null,
    time_utc text not null,
    body text not null,
    updated_at text not null,
    primary key (source, value_id)
);
create index if not exists events_time on events (time_utc);
create table if not exists refreshes (source text primary key, at text not null, ok integer not null, message text);
"""


class CalendarStore:
    def __init__(self, path: Path | str = ":memory:") -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript(_SCHEMA)

    def upsert(self, events: Iterable[EconomicEvent], now: datetime) -> int:
        """Insert or replace by (source, value_id): a revised, delayed or rescheduled release overwrites
        the old row. Returns the number of rows written."""
        rows = [
            (e.source, e.value_id, e.time_utc.isoformat(), e.model_dump_json(), now.isoformat())
            for e in events
        ]
        with self.db:
            self.db.executemany(
                "insert into events values (?, ?, ?, ?, ?) on conflict(source, value_id) do update set "
                "time_utc=excluded.time_utc, body=excluded.body, updated_at=excluded.updated_at",
                rows,
            )
        return len(rows)

    def remove_missing(self, source: str, start: datetime, end: datetime, keep: set[str]) -> int:
        """Delete events of ``source`` in [start, end) that the source no longer lists (cancelled)."""
        found = self.db.execute(
            "select value_id from events where source=? and time_utc>=? and time_utc<?",
            (source, start.isoformat(), end.isoformat()),
        ).fetchall()
        gone = [v for (v,) in found if v not in keep]
        with self.db:
            self.db.executemany(
                "delete from events where source=? and value_id=?", [(source, v) for v in gone]
            )
        return len(gone)

    def between(self, start: datetime, end: datetime, source: str | None = None) -> list[EconomicEvent]:
        q = "select body from events where time_utc>=? and time_utc<?"
        args: list[str] = [start.isoformat(), end.isoformat()]
        if source:
            q += " and source=?"
            args.append(source)
        rows = self.db.execute(q + " order by time_utc", args).fetchall()
        return [EconomicEvent.model_validate_json(b) for (b,) in rows]

    def mark_refresh(self, source: str, at: datetime, ok: bool, message: str = "") -> None:
        with self.db:
            self.db.execute(
                "insert into refreshes values (?, ?, ?, ?) on conflict(source) do update set at=excluded.at, "
                "ok=excluded.ok, message=excluded.message",
                (source, at.isoformat(), int(ok), message),
            )

    def last_good_refresh(self, source: str) -> datetime | None:
        row = self.db.execute("select at from refreshes where source=? and ok=1", (source,)).fetchone()
        if row is None:
            # a failed refresh overwrites the row; fall back to the newest stored update
            row = self.db.execute("select max(updated_at) from events where source=?", (source,)).fetchone()
        return datetime.fromisoformat(row[0]) if row and row[0] else None


class Calendar:
    def __init__(
        self,
        source: CalendarSource | None,
        store: CalendarStore | None = None,
        *,
        instruments: InstrumentMap | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.source = source
        self.store = store or CalendarStore()
        self.instruments = instruments or InstrumentMap()
        self._now = now

    async def refresh(
        self, back: timedelta = timedelta(days=7), ahead: timedelta = timedelta(days=14)
    ) -> str | None:
        """Fetch [now−back, now+ahead), store it and recompute surprises. Returns an error message or None."""
        if self.source is None:
            return "no calendar source configured"
        now = self._now()
        start, end = now - back, now + ahead
        try:
            events = await self.source.events(start, end)
        except Exception as e:  # any outage: keep old data, report, and let the risk filter fail safe
            self.store.mark_refresh(self.source.name, now, False, str(e)[:300])
            return f"calendar refresh failed: {e}"
        history = self.store.between(now - timedelta(days=5 * 365 + 30), end, self.source.name)
        merged = {e.value_id: e for e in history} | {e.value_id: e for e in events}
        scored = [e for e in with_surprises(merged.values()) if start <= e.time_utc < end]
        self.store.upsert(scored, now)
        self.store.remove_missing(self.source.name, start, end, {e.value_id for e in events})
        self.store.mark_refresh(self.source.name, now, True)
        return None

    def import_history(self, events: list[EconomicEvent]) -> int:
        """Bulk load (e.g. the MT5 export back to 2017) with surprises computed."""
        return self.store.upsert(with_surprises(events), self._now())

    def age(self) -> timedelta | None:
        """How old the newest successful refresh is; None if the calendar has never loaded."""
        if self.source is None:
            return None
        last = self.store.last_good_refresh(self.source.name)
        return None if last is None else self._now() - last

    def events(self, start: datetime, end: datetime) -> list[EconomicEvent]:
        return self.store.between(start, end, self.source.name if self.source else None)

    def for_symbol(
        self, symbol: str, start: datetime, end: datetime, min_tier: Tier = Tier.THREE
    ) -> list[EconomicEvent]:
        return [
            e
            for e in self.events(start, end)
            if e.tier <= min_tier and self.instruments.affects(e.currency, symbol)
        ]

    def upcoming(self, symbol: str, days: int = 7) -> list[EconomicEvent]:
        """Medium/high-impact events in the next ``days`` that move this symbol (the UI's events strip)."""
        now = self._now()
        seen: dict[tuple[datetime, str, str], EconomicEvent] = {}  # some calendars list one release twice
        for e in self.for_symbol(symbol, now, now + timedelta(days=days)):
            if e.impact.value in ("medium", "high"):
                key = (e.time_utc, e.currency, e.title.strip().lower())
                if key not in seen or e.impact.value == "high":
                    seen[key] = e
        return list(seen.values())

    def last_released(self, currency: str, before: datetime) -> EconomicEvent | None:
        past = [
            e
            for e in self.events(before - timedelta(days=7), before)
            if e.currency == currency and e.released
        ]
        return past[-1] if past else None
