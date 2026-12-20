"""News monitor (T08 part C, steps 12–14): breaking-news protection, event features and the N5 forward-test log.

- Polls the headline sources the user switched on, merges duplicates, tags each story once.
- On a shock, or a headline of importance 4+ about a watched market: new entries on that market (and its close
  relatives) are paused for 15–30 minutes, open stops are checked against the current spread, the user is told
  ("Unusual move in gold +1.2% in 1 minute — likely: '…'"), at most once per market per 10 minutes. Optionally
  intraday risk is halved (off by default).
- ``features(symbol, t)`` gives strategies and the probability model the event features.
- Every tagged headline is logged with the price at tag time; returns at +15 min, +1 h and +1 day are filled in
  later. The N5 (news sentiment) strategy is judged only on this log, collected after install, so the tagger
  can never have seen the outcome.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import Field

from app.domain import Bar, canonical_symbol
from app.domain.base import DomainModel

from .calendar import Calendar
from .events import Tier
from .headlines import Headline, NewsSource, dedupe, similar
from .risk import EventRiskFilter
from .shock import M1Builder, Shock, ShockDetector, related
from .tagger import Direction, HeadlineTagger, Tag

ALERT_GAP = timedelta(minutes=10)
LINK_WINDOW = timedelta(minutes=10)
N5_HORIZONS = {"r15m": timedelta(minutes=15), "r1h": timedelta(hours=1), "r1d": timedelta(days=1)}


class NewsSettings(DomainModel):
    central_banks: bool = True  # public RSS, no key
    gdelt: bool = False
    alpaca: bool = False  # these three need the user's key in the vault
    massive: bool = False
    cryptopanic: bool = False
    ai_tagging: bool = True  # used only when an Anthropic key is saved
    daily_ai_budget_usd: float = Field(default=0.20, ge=0, le=5)
    breaking_importance: int = Field(default=4, ge=3, le=5)
    pause_minutes: int = Field(default=20, ge=15, le=30)
    cut_intraday_risk: bool = False
    sensitive_window_hours: float = Field(default=2.0, ge=0.5, le=6)

    @classmethod
    def load(cls, path: Path) -> NewsSettings:
        try:
            return cls.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()

    def save(self, path: Path) -> None:
        path.write_text(self.model_dump_json(indent=2), encoding="utf-8")


class NewsStore:
    def __init__(self, path: Path | str = ":memory:") -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        with self.db:
            self.db.execute("create table if not exists headlines (id text primary key, published text, "
                            "headline text, tag text)")  # fmt: skip
            self.db.execute("create index if not exists headlines_published on headlines (published)")
            self.db.execute("create table if not exists shocks (symbol text, at text, ret real, z real, why text, "
                            "headline text)")  # fmt: skip
            self.db.execute("create table if not exists n5 (id text, symbol text, tagged_at text, price real, "
                            "direction text, importance integer, r15m real, r1h real, r1d real, "
                            "primary key (id, symbol))")  # fmt: skip

    def put(self, h: Headline, t: Tag) -> None:
        with self.db:
            self.db.execute("insert or replace into headlines values (?, ?, ?, ?)",
                            (h.id, h.published.isoformat(), h.model_dump_json(), t.model_dump_json()))  # fmt: skip

    def has(self, hid: str) -> bool:
        return self.db.execute("select 1 from headlines where id = ?", (hid,)).fetchone() is not None

    def between(self, start: datetime, end: datetime) -> list[tuple[Headline, Tag]]:
        rows = self.db.execute("select headline, tag from headlines where published >= ? and published < ? "
                               "order by published", (start.isoformat(), end.isoformat()))  # fmt: skip
        return [(Headline.model_validate_json(a), Tag.model_validate_json(b)) for a, b in rows]

    def add_shock(self, s: Shock, headline: str | None) -> None:
        with self.db:
            self.db.execute("insert into shocks values (?, ?, ?, ?, ?, ?)",
                            (s.symbol, s.at.isoformat(), s.ret, s.z, s.why, headline))  # fmt: skip

    def shocks(self, since: datetime) -> list[dict[str, Any]]:
        rows = self.db.execute("select symbol, at, ret, z, why, headline from shocks where at >= ? order by at",
                               (since.isoformat(),))  # fmt: skip
        return [
            {"symbol": a, "at": b, "ret": c, "z": d, "why": e, "headline": f} for a, b, c, d, e, f in rows
        ]


@dataclass
class NewsMonitor:
    store: NewsStore
    tagger: HeadlineTagger
    watched: Callable[[], Sequence[str]]  # the broker's symbol names
    risk: EventRiskFilter | None = None
    calendar: Calendar | None = None
    sources: list[NewsSource] = field(default_factory=list)
    settings: NewsSettings = field(default_factory=NewsSettings)
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    notify: Callable[[str, str, dict[str, Any]], None] | None = None  # (event, text, data)
    price: Callable[[str], float | None] = lambda _s: None  # current mid, for the N5 log
    check_stops: Callable[[str], Awaitable[list[str]]] | None = (
        None  # warnings for stops too close to the spread
    )
    reduce: Callable[[str], Awaitable[None]] | None = None  # halve intraday risk (only with the option on)
    gpr: Callable[[datetime], tuple[float | None, float | None]] | None = None
    errors: dict[str, str] = field(default_factory=dict)
    _last_fetch: dict[str, datetime] = field(default_factory=dict)
    _last_alert: dict[str, datetime] = field(default_factory=dict)
    _detectors: dict[str, ShockDetector] = field(default_factory=dict)
    _builder: M1Builder = field(default_factory=M1Builder)
    _active: dict[str, tuple[datetime, Shock]] = field(default_factory=dict)  # canonical → (until, shock)

    # ------------------------------------------------------------ symbols

    def _broker(self) -> dict[str, str]:
        return {canonical_symbol(w): w for w in self.watched()}

    def _pause(self, canon: str, minutes: int, reason: str) -> list[str]:
        """Pause new entries on a watched market and its relatives. Returns the broker names paused."""
        now = self.clock()
        names = self._broker()
        hit = [names[c] for c in ({canon} | related(canon)) if c in names]
        if self.risk is not None:
            for c in {canon} | related(canon):
                self.risk.add_cooldown(c, now + timedelta(minutes=minutes), reason)
        return hit

    def _alert(self, key: str, event: str, text: str, data: dict[str, Any]) -> bool:
        now = self.clock()
        last = self._last_alert.get(key)
        if last is not None and now - last < ALERT_GAP:  # headline floods: one per market per 10 minutes
            return False
        self._last_alert[key] = now
        if self.notify is not None:
            self.notify(event, text, data)
        return True

    # ------------------------------------------------------------ headlines

    def due(self) -> list[NewsSource]:
        now = self.clock()
        return [
            s
            for s in self.sources
            if now - self._last_fetch.get(s.name, datetime.min.replace(tzinfo=UTC)) >= s.every
        ]

    async def poll(self) -> list[tuple[Headline, Tag]]:
        """Fetch the sources that are due, keep new stories, tag them, protect and alert. Never raises."""
        now = self.clock()
        fetched: list[Headline] = []
        for s in self.due():
            # first poll: the last two days, so the screens have context (only < 1 h old news can pause trading)
            since = self._last_fetch.get(s.name, now - timedelta(hours=48)) - timedelta(minutes=5)
            self._last_fetch[s.name] = now
            try:
                fetched += await s.fetch(since)
                self.errors.pop(s.name, None)
            except Exception as e:  # one bad feed never stops the others
                self.errors[s.name] = f"{type(e).__name__}: {str(e)[:120]}"
        return await self.ingest(fetched)

    async def ingest(self, fetched: Sequence[Headline]) -> list[tuple[Headline, Tag]]:
        now = self.clock()
        recent = self.store.between(now - timedelta(hours=12), now + timedelta(hours=1))
        fresh = []
        for h in dedupe(fetched):
            if self.store.has(h.id):
                continue
            twin = next(((oh, ot) for oh, ot in recent if similar(oh.title, h.title)
                         and abs(oh.published - h.published) <= timedelta(hours=6)), None)  # fmt: skip
            if twin is not None:  # same story from another outlet: one item, listing every source
                oh, ot = twin
                srcs = list(dict.fromkeys([*oh.sources, *(h.sources or [h.source])]))
                self.store.put(oh.model_copy(update={"sources": srcs}), ot)
                continue
            fresh.append(h)
        if not fresh:
            return []
        watched = list(self.watched())
        tags = self.tagger.tag(fresh, watched)
        out = []
        for h, t in zip(fresh, tags, strict=True):
            self.store.put(h, t)
            out.append((h, t))
            self._log_n5(h, t)
            if (
                t.importance >= self.settings.breaking_importance
                and t.assets
                and now - h.published <= timedelta(hours=1)
            ):
                await self._breaking(h, t)
        return out

    async def _breaking(self, h: Headline, t: Tag) -> None:
        mins = self.settings.pause_minutes
        reason = f"Paused {mins} min after breaking news: '{h.title[:90]}'"
        for a in t.assets:
            names = self._pause(a, mins, reason)
            if not names:
                continue
            warn = await self._protect(names[0])
            hint = next((x.direction for x in t.direction_hint if x.asset == a), Direction.UNCLEAR)
            typical = "" if hint is Direction.UNCLEAR else f" Typical reaction: {a} {hint.value}."
            self._alert(a, "breaking", f"Breaking news for {names[0]}: '{h.title[:120]}'.{typical} New trades on "
                        f"{', '.join(names)} paused for {mins} min.{' ' + ' '.join(warn) if warn else ''}",
                        {"symbol": names[0], "importance": t.importance, "url": h.url})  # fmt: skip

    def _log_n5(self, h: Headline, t: Tag) -> None:
        names = self._broker()
        for a in t.assets:
            p = self.price(names.get(a, a))
            if p is None:
                continue
            hint = next((x.direction.value for x in t.direction_hint if x.asset == a), "unclear")
            with self.store.db:
                self.store.db.execute("insert or ignore into n5 values (?, ?, ?, ?, ?, ?, null, null, null)",
                                      (h.id, a, self.clock().isoformat(), p, hint, t.importance))  # fmt: skip

    def fill_returns(self) -> int:
        """Fill N5 returns whose horizon has passed (price now ÷ price at tag time − 1)."""
        now = self.clock()
        names = self._broker()
        n = 0
        rows = self.store.db.execute("select id, symbol, tagged_at, price, r15m, r1h, r1d from n5 "
                                     "where r1d is null").fetchall()  # fmt: skip
        for hid, sym, at, p0, *have in rows:
            age = now - datetime.fromisoformat(at)
            for (col, horizon), cur in zip(N5_HORIZONS.items(), have, strict=True):
                if cur is None and horizon <= age < horizon + timedelta(minutes=30):
                    p = self.price(names.get(sym, sym))
                    if p is not None and p0:
                        with self.store.db:
                            self.store.db.execute(f"update n5 set {col} = ? where id = ? and symbol = ?",
                                                  (p / p0 - 1, hid, sym))  # fmt: skip
                        n += 1
                elif cur is None and age >= horizon + timedelta(
                    minutes=30
                ):  # missed (app was closed): mark so
                    with self.store.db:
                        self.store.db.execute(f"update n5 set {col} = 'missed' where id = ? and symbol = ?",
                                              (hid, sym))  # fmt: skip
        return n

    # ------------------------------------------------------------ shocks

    def on_quote(self, symbol: str, bid: Decimal, ask: Decimal, at: datetime) -> Shock | None:
        bar = self._builder.add(symbol, bid, ask, at)
        return self.on_bar(symbol, bar) if bar is not None else None

    def on_bar(self, symbol: str, bar: Bar) -> Shock | None:
        det = self._detectors.setdefault(symbol, ShockDetector(symbol))
        s = det.update(bar)
        if s is not None:
            self._shock(s)
        return s

    def _shock(self, s: Shock) -> None:
        canon = canonical_symbol(s.symbol)
        mins = self.settings.pause_minutes
        names = self._pause(canon, mins, f"Paused {mins} min after an unusual move in {s.symbol}")
        until = s.at + timedelta(minutes=mins)
        self._active[canon] = (until, s)
        for c in related(canon):
            self._active[c] = (until, s)
        link = self.headline_near(canon, s.at)
        self.store.add_shock(s, link.title if link else None)
        likely = f" — likely: '{link.title[:120]}'" if link else ""
        text = f"{s.text()}{likely}. New trades on {', '.join(names) or s.symbol} paused for {mins} min."
        if (
            self._alert(canon, "shock", text, {"symbol": s.symbol, "ret": s.ret})
            and self.check_stops is not None
        ):
            with contextlib.suppress(Exception):
                import asyncio

                asyncio.get_running_loop().create_task(self._after_shock(s.symbol))

    async def _after_shock(self, symbol: str) -> None:
        warn = await self._protect(symbol)
        if warn and self.notify is not None:
            self.notify("stops", " ".join(warn), {"symbol": symbol})

    async def _protect(self, symbol: str) -> list[str]:
        warn: list[str] = []
        if self.check_stops is not None:
            with contextlib.suppress(Exception):
                warn = await self.check_stops(symbol)
        if self.settings.cut_intraday_risk and self.reduce is not None:
            with contextlib.suppress(Exception):
                await self.reduce(symbol)
                warn.append(f"Intraday trades on {symbol} were halved (your setting).")
        return warn

    def headline_near(self, canon: str, at: datetime) -> Headline | None:
        """The most important tagged headline about this market (or a relative) within ±10 minutes."""
        group = {canon} | related(canon)
        near = [
            (h, t) for h, t in self.store.between(at - LINK_WINDOW, at + LINK_WINDOW) if group & set(t.assets)
        ]
        if not near:
            return None
        return max(near, key=lambda x: (x[1].importance, -abs((x[0].published - at).total_seconds())))[0]

    def shock_active(self, symbol: str, t: datetime | None = None) -> Shock | None:
        t = t or self.clock()
        a = self._active.get(canonical_symbol(symbol))
        return a[1] if a is not None and t < a[0] else None

    # ------------------------------------------------------------ views and features

    def why(self, symbol: str, hours: int = 24) -> dict[str, Any]:
        """For 'Why is it moving?': recent headlines about this market, and the shock flag."""
        now = self.clock()
        canon = canonical_symbol(symbol)
        items = [(h, t) for h, t in self.store.between(now - timedelta(hours=hours), now + timedelta(minutes=5))
                 if canon in t.assets]  # fmt: skip
        items.sort(key=lambda x: (-x[1].importance, -x[0].published.timestamp()))
        s = self.shock_active(symbol)
        return {"headlines": [headline_view(h, t, canon) for h, t in items[:6]],
                "shock": None if s is None else {"text": s.text(), "at": s.at.isoformat(), "ret": s.ret}}  # fmt: skip

    def recent(self, hours: int = 24, min_importance: int = 1) -> list[dict[str, Any]]:
        now = self.clock()
        rows = [(h, t) for h, t in self.store.between(now - timedelta(hours=hours), now + timedelta(minutes=5))
                if t.importance >= min_importance]  # fmt: skip
        return [headline_view(h, t) for h, t in reversed(rows)]

    def features(self, symbol: str, t: datetime) -> dict[str, Any]:
        """Event features for strategies and the probability model (T27). Only data known at ``t``."""
        out: dict[str, Any] = {"minutes_to_next_tier1": None, "minutes_since_last_tier1": None,
                               "last_z_surprise": {}, "shock_active": self.shock_active(symbol, t) is not None,
                               "headline_count_1h": {i: 0 for i in range(1, 6)}, "gpr_level": None,
                               "gpr_change": None, "news_sentiment_1h": 0.0}  # fmt: skip
        if self.calendar is not None:
            ev = self.calendar.for_symbol(
                symbol, t - timedelta(days=7), t + timedelta(days=7), min_tier=Tier.ONE
            )
            nxt = [e for e in ev if e.time_utc > t]
            past = [e for e in ev if e.time_utc <= t]
            if nxt:
                out["minutes_to_next_tier1"] = round((min(e.time_utc for e in nxt) - t).total_seconds() / 60)
            if past:
                out["minutes_since_last_tier1"] = round(
                    (t - max(e.time_utc for e in past)).total_seconds() / 60
                )
            for e in self.calendar.for_symbol(symbol, t - timedelta(days=7), t):
                if e.z_surprise is not None and e.time_utc <= t:
                    out["last_z_surprise"][e.currency] = e.z_surprise  # latest wins (ordered by time)
        canon = canonical_symbol(symbol)
        score = 0.0
        for _h, tag in self.store.between(t - timedelta(hours=1), t):
            if canon not in tag.assets:
                continue
            out["headline_count_1h"][tag.importance] += 1
            d = next((x.direction for x in tag.direction_hint if x.asset == canon), Direction.UNCLEAR)
            score += {Direction.UP: 1, Direction.DOWN: -1, Direction.UNCLEAR: 0}[d] * tag.importance / 5
        out["news_sentiment_1h"] = round(score, 2)  # N5 forward test only
        if self.gpr is not None:
            out["gpr_level"], out["gpr_change"] = self.gpr(t)
        return out

    def status(self) -> dict[str, Any]:
        return {"sources": [{"name": s.name, "last": self._last_fetch[s.name].isoformat()
                             if s.name in self._last_fetch else None, "error": self.errors.get(s.name)}
                            for s in self.sources],
                "notes": [m for k, m in self.errors.items() if k not in {s.name for s in self.sources}],
                "tagger": self.tagger.mode, "ai_spent_today": round(self.tagger.spent_today(), 4),
                "ai_budget": self.settings.daily_ai_budget_usd, "tagger_note": self.tagger.last_error or None}  # fmt: skip


def headline_view(h: Headline, t: Tag, focus: str | None = None) -> dict[str, Any]:
    hints = [{"asset": x.asset, "direction": x.direction.value} for x in t.direction_hint
             if x.direction is not Direction.UNCLEAR and (focus is None or x.asset == focus)]  # fmt: skip
    return {"id": h.id, "title": h.title, "source": h.source, "sources": h.sources or [h.source], "url": h.url,
            "published": h.published.isoformat(), "category": t.category.value, "importance": t.importance,
            "assets": t.assets, "typical_reaction": hints, "explanation": t.one_line_explanation,
            "novelty": t.novelty.value, "method": t.method}  # fmt: skip


def gpr_lookup(path: Path) -> Callable[[datetime], tuple[float | None, float | None]] | None:
    """The geopolitical risk index from the user's CSV, if they saved one."""
    if not path.exists():
        return None
    from .headlines import GprIndex

    idx = GprIndex.from_csv(path)
    return lambda t: idx.level(t.date())
