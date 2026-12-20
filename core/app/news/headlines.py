"""Headlines (T08 part C): where they come from and how duplicates are merged.

Every source is optional. The central banks' public RSS feeds need no key. The others use the user's own key,
kept in the vault (write-only), and are switched on in Settings:

- central-bank RSS: Fed (press releases, speeches), ECB, BoE, BoJ, SNB, BoC (RBA blocks automated readers);
- Alpaca News (Benzinga), Massive news, CryptoPanic: the user's key;
- GDELT 2.0 (15-minute global news, no key; one request every 5 s at most);
- the Caldara–Iacoviello geopolitical risk index (daily), from a CSV the user downloads.

Only public news comes in here. Nothing about the user's account goes out: the requests carry the feed's own
query (symbols, a time window) and, where the service needs one, the user's key.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Protocol

from pydantic import AwareDatetime, Field, field_validator

from app.domain.base import DomainModel

USER_AGENT = "TradingCompanion/0.1 (personal trading app)"


class Headline(DomainModel):
    title: str
    source: str  # e.g. "Fed", "ECB", "Benzinga via Alpaca"
    url: str = ""
    published: AwareDatetime
    summary: str = ""
    symbols: list[str] = Field(default_factory=list)  # tickers the provider attached, if any
    sources: list[str] = Field(default_factory=list)  # every outlet that ran this story (after merging)

    _utc = field_validator("published")(lambda v: v.astimezone(UTC))

    @property
    def id(self) -> str:
        """Stable id: the URL's hash (or the title's when there is no URL). Used as the tag cache key."""
        key = self.url or f"{self.source}|{normalise(self.title)}"
        return hashlib.sha256(key.encode()).hexdigest()[:16]


class NewsSource(Protocol):
    name: str
    every: timedelta  # how often to ask

    async def fetch(self, since: datetime) -> list[Headline]: ...


# ---------------------------------------------------------------- helpers


def normalise(title: str) -> str:
    t = re.sub(r"^\d{4}-\d{2}-\d{2}\s*[-–]\s*", "", title)  # SNB: "2026-12-15 - Management takeover ..."
    t = re.sub(r"[^a-z0-9%.\s]", " ", t.lower())
    return re.sub(r"\s+", " ", t).strip()


def _get(url: str, headers: dict[str, str] | None = None, timeout: float = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data: bytes = r.read()
        return data


async def _get_json(url: str, headers: dict[str, str] | None = None) -> Any:
    return json.loads(await asyncio.to_thread(_get, url, headers))


def _when(text: str | None) -> datetime | None:
    if not text:
        return None
    text = text.strip()
    try:
        d = parsedate_to_datetime(text)  # RFC 822 (RSS 2.0)
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        pass
    for fmt in ("%Y%m%dT%H%M%SZ",):  # GDELT
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=UTC)
        except ValueError:
            pass
    try:
        d = datetime.fromisoformat(text.replace("Z", "+00:00"))  # ISO 8601 (Atom, dc:date)
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    except ValueError:
        return None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_feed(data: bytes, source: str) -> list[Headline]:
    """RSS 2.0, RSS 1.0 (RDF) and Atom. Items without a title or a date are dropped."""
    root = ET.fromstring(data)  # the standard library does not fetch external entities
    out: list[Headline] = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        f: dict[str, str] = {}
        for c in el:
            name = _local(c.tag)
            if name == "link" and c.get("href"):
                f.setdefault("link", c.get("href", ""))
            elif c.text and name not in f:
                f[name] = c.text.strip()
        title = f.get("title", "")
        when = _when(f.get("pubDate") or f.get("date") or f.get("published") or f.get("updated"))
        if not title or when is None:
            continue
        summary = re.sub(r"<[^>]+>", " ", f.get("description") or f.get("summary") or "")
        out.append(Headline(title=re.sub(r"\s+", " ", title), source=source, url=f.get("link", ""),
                            published=when, summary=re.sub(r"\s+", " ", summary).strip()[:400]))  # fmt: skip
    return out


# ---------------------------------------------------------------- sources


CENTRAL_BANK_FEEDS: dict[str, str] = {
    "Fed": "https://www.federalreserve.gov/feeds/press_all.xml",
    "Fed speeches": "https://www.federalreserve.gov/feeds/speeches.xml",
    "ECB": "https://www.ecb.europa.eu/rss/press.html",
    "BoE": "https://www.bankofengland.co.uk/rss/news",
    "BoJ": "https://www.boj.or.jp/en/rss/whatsnew.xml",
    "SNB": "https://www.snb.ch/public/en/rss/pressrel",
    "BoC": "https://www.bankofcanada.ca/content_type/press-releases/feed/",
}


@dataclass
class RssSource:
    name: str
    url: str
    every: timedelta = timedelta(minutes=5)

    async def fetch(self, since: datetime) -> list[Headline]:
        data = await asyncio.to_thread(_get, self.url)
        return [h for h in parse_feed(data, self.name) if h.published >= since]


def central_bank_sources() -> list[RssSource]:
    return [RssSource(n, u) for n, u in CENTRAL_BANK_FEEDS.items()]


@dataclass
class AlpacaNews:
    """Alpaca market-data news (Benzinga; history from 2015). The user's own key id and secret."""

    key_id: str
    secret: str
    symbols: Sequence[str] = ()
    name: str = "Alpaca"
    every: timedelta = timedelta(minutes=2)
    url: str = "https://data.alpaca.markets/v1beta1/news"

    async def fetch(self, since: datetime) -> list[Headline]:
        q = {"start": since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": "50", "sort": "desc"}
        if self.symbols:
            q["symbols"] = ",".join(self.symbols)
        body = await _get_json(f"{self.url}?{urllib.parse.urlencode(q)}",
                               {"APCA-API-KEY-ID": self.key_id, "APCA-API-SECRET-KEY": self.secret})  # fmt: skip
        return parse_alpaca(body)


def parse_alpaca(body: dict[str, Any]) -> list[Headline]:
    out = []
    for n in body.get("news", []):
        when = _when(n.get("created_at"))
        if n.get("headline") and when:
            out.append(Headline(title=n["headline"], source=f"{n.get('source') or 'Benzinga'} via Alpaca",
                                url=n.get("url") or "", published=when, summary=(n.get("summary") or "")[:400],
                                symbols=list(n.get("symbols") or [])))  # fmt: skip
    return out


@dataclass
class MassiveNews:
    """Massive (formerly Polygon.io) reference news. The user's own key, sent as a header."""

    api_key: str
    name: str = "Massive"
    every: timedelta = timedelta(minutes=5)
    url: str = "https://api.massive.com/v2/reference/news"

    async def fetch(self, since: datetime) -> list[Headline]:
        q = {"published_utc.gte": since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": "50",
             "order": "desc", "sort": "published_utc"}  # fmt: skip
        body = await _get_json(
            f"{self.url}?{urllib.parse.urlencode(q)}", {"Authorization": f"Bearer {self.api_key}"}
        )
        return parse_massive(body)


def parse_massive(body: dict[str, Any]) -> list[Headline]:
    out = []
    for n in body.get("results", []):
        when = _when(n.get("published_utc"))
        if n.get("title") and when:
            pub = (n.get("publisher") or {}).get("name") or "Massive"
            out.append(Headline(title=n["title"], source=pub, url=n.get("article_url") or "", published=when,
                                summary=(n.get("description") or "")[:400], symbols=list(n.get("tickers") or [])))  # fmt: skip
    return out


@dataclass
class CryptoPanic:
    """CryptoPanic (free token, 5 requests/s). The service takes the token in the query string, so the URL
    is never logged."""

    token: str
    name: str = "CryptoPanic"
    every: timedelta = timedelta(minutes=2)
    url: str = "https://cryptopanic.com/api/developer/v2/posts/"

    async def fetch(self, since: datetime) -> list[Headline]:
        q = {"auth_token": self.token, "public": "true", "kind": "news"}
        body = await _get_json(f"{self.url}?{urllib.parse.urlencode(q)}")
        return [h for h in parse_cryptopanic(body) if h.published >= since]


def parse_cryptopanic(body: dict[str, Any]) -> list[Headline]:
    out = []
    for n in body.get("results", []):
        when = _when(n.get("published_at"))
        if n.get("title") and when:
            src = (n.get("source") or {}).get("title") or "CryptoPanic"
            coins = [c.get("code", "") for c in n.get("currencies") or [] if c.get("code")]
            out.append(Headline(title=n["title"], source=src, url=n.get("url") or n.get("original_url") or "",
                                published=when, symbols=coins))  # fmt: skip
    return out


@dataclass
class Gdelt:
    """GDELT 2.0 DOC API: the last 15 minutes of world news matching a query (no key). At most one request
    every 5 seconds, so one combined query every 15 minutes."""

    query: str = ('(gold OR "federal reserve" OR "central bank" OR inflation OR sanctions OR missile OR '
                  'invasion OR bitcoin OR "oil prices") sourcelang:english')  # fmt: skip
    name: str = "GDELT"
    every: timedelta = timedelta(minutes=15)
    url: str = "https://api.gdeltproject.org/api/v2/doc/doc"

    async def fetch(self, since: datetime) -> list[Headline]:
        q = {"query": self.query, "mode": "artlist", "format": "json", "maxrecords": "75", "timespan": "15min",
             "sort": "datedesc"}  # fmt: skip
        body = await _get_json(f"{self.url}?{urllib.parse.urlencode(q)}")
        return [h for h in parse_gdelt(body) if h.published >= since]


def parse_gdelt(body: dict[str, Any]) -> list[Headline]:
    out = []
    for a in body.get("articles", []):
        when = _when(a.get("seendate"))
        if a.get("title") and when:
            out.append(Headline(title=a["title"], source=a.get("domain") or "GDELT", url=a.get("url") or "",
                                published=when))  # fmt: skip
    return out


class GprIndex:
    """Caldara–Iacoviello daily geopolitical risk index. The user saves the daily file as CSV (columns ``date``
    and ``GPRD``); nothing is downloaded automatically."""

    def __init__(self, rows: Iterable[tuple[date, float]] = ()) -> None:
        self.rows = sorted(rows)

    @classmethod
    def from_csv(cls, path: Path) -> GprIndex:
        rows = []
        with path.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                d = r.get("date") or r.get("DATE") or ""
                v = r.get("GPRD") or r.get("gprd") or ""
                try:
                    rows.append((datetime.fromisoformat(d[:10]).date(), float(v)))
                except ValueError:
                    continue
        return cls(rows)

    def level(self, on: date) -> tuple[float | None, float | None]:
        """(index on or before ``on``, change against its 30-day average)."""
        past = [v for d, v in self.rows if d <= on]
        if not past:
            return None, None
        base = past[-31:-1]
        return past[-1], (past[-1] - sum(base) / len(base)) if base else None


# ---------------------------------------------------------------- de-duplication


def similar(a: str, b: str) -> bool:
    """Same story? Token overlap or near-identical wording, after normalising."""
    x, y = normalise(a), normalise(b)
    if x == y:
        return True
    tx, ty = set(x.split()), set(y.split())
    if tx and ty and len(tx & ty) / len(tx | ty) >= 0.6:
        return True
    return SequenceMatcher(None, x, y).ratio() >= 0.85


def dedupe(items: Iterable[Headline], window: timedelta = timedelta(hours=6)) -> list[Headline]:
    """One item per story: the earliest copy is kept and lists every outlet that ran it."""
    kept: list[Headline] = []
    for h in sorted(items, key=lambda x: x.published):
        for i, k in enumerate(kept):
            if abs(h.published - k.published) <= window and similar(h.title, k.title):
                srcs = list(dict.fromkeys([*(k.sources or [k.source]), *(h.sources or [h.source])]))
                kept[i] = k.model_copy(update={"sources": srcs, "symbols": sorted({*k.symbols, *h.symbols})})
                break
        else:
            kept.append(h if h.sources else h.model_copy(update={"sources": [h.source]}))
    return kept
