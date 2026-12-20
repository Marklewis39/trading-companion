"""T08 part C: headline sources, parsing and de-duplication."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.news.headlines import (
    GprIndex,
    Headline,
    RssSource,
    dedupe,
    parse_alpaca,
    parse_cryptopanic,
    parse_feed,
    parse_gdelt,
    parse_massive,
)

FIX = Path(__file__).parent / "fixtures"


def test_parses_rss2_rdf_and_dc_date_feeds() -> None:
    fed = parse_feed((FIX / "feed_fed.xml").read_bytes(), "Fed")
    boc = parse_feed((FIX / "feed_boc.xml").read_bytes(), "BoC")  # RSS 1.0 (RDF) with dc:date
    snb = parse_feed((FIX / "feed_snb.xml").read_bytes(), "SNB")
    for items in (fed, boc, snb):
        assert len(items) == 3
        assert all(h.title and h.url.startswith("https://") and h.published.tzinfo is UTC for h in items)
    assert any("policy rate" in h.title.lower() for h in boc)
    assert fed[0].published == datetime(2026, 12, 11, 16, 0, tzinfo=UTC)  # "Fri, 11 Dec 2026 16:00:00 GMT"


def test_rss_source_keeps_only_new_items(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.news.headlines as hl

    data = (FIX / "feed_fed.xml").read_bytes()
    monkeypatch.setattr(hl, "_get", lambda url, headers=None, timeout=20: data)  # no network in tests
    items = asyncio.run(RssSource("Fed", "https://example").fetch(datetime(2026, 12, 11, tzinfo=UTC)))
    assert items and all(h.published >= datetime(2026, 12, 11, tzinfo=UTC) for h in items)


def test_provider_json_parsers() -> None:
    a = parse_alpaca({"news": [{"id": 1, "headline": "Fed raises rates", "source": "benzinga", "url": "https://x/1",
                                "created_at": "2026-12-16T19:00:05Z", "symbols": ["SPY"], "summary": "s"}]})  # fmt: skip
    m = parse_massive({"results": [{"title": "Apple beats", "published_utc": "2026-12-16T19:00:00Z",
                                    "article_url": "https://x/2", "tickers": ["AAPL"], "publisher": {"name": "Zacks"}}]})  # fmt: skip
    c = parse_cryptopanic({"results": [{"title": "Exchange hacked", "published_at": "2026-12-16T19:01:00Z",
                                        "currencies": [{"code": "BTC"}], "source": {"title": "CoinDesk"}}]})  # fmt: skip
    g = parse_gdelt({"articles": [{"title": "Missile strike", "seendate": "20261216T190000Z", "domain": "bbc.co.uk",
                                   "url": "https://x/3"}]})  # fmt: skip
    assert a[0].symbols == ["SPY"] and a[0].source == "benzinga via Alpaca"
    assert m[0].source == "Zacks" and c[0].symbols == ["BTC"] and g[0].source == "bbc.co.uk"
    assert g[0].published == datetime(2026, 12, 16, 19, tzinfo=UTC)


def test_same_story_from_three_outlets_is_one_item() -> None:
    t = datetime(2026, 12, 16, 19, tzinfo=UTC)
    items = [
        Headline(
            title="Fed raises interest rates by 25 basis points",
            source="Reuters",
            url="https://r/1",
            published=t,
        ),
        Headline(
            title="Fed raises interest rates by 25 basis points to 4.75%",
            source="AP",
            url="https://a/1",
            published=t + timedelta(minutes=2),
        ),
        Headline(
            title="FED RAISES INTEREST RATES BY 25 BASIS POINTS",
            source="CNBC",
            url="https://c/1",
            published=t + timedelta(minutes=4),
        ),
        Headline(title="ECB holds rates steady", source="Reuters", url="https://r/2", published=t),
    ]
    out = dedupe(items)
    assert len(out) == 2
    fed = next(h for h in out if "Fed" in h.title)
    assert fed.sources == ["Reuters", "AP", "CNBC"] and fed.url == "https://r/1"  # the first copy is kept


def test_geopolitical_risk_index_from_csv(tmp_path: Path) -> None:
    f = tmp_path / "gpr.csv"
    rows = ["date,GPRD"] + [f"2026-11-{d:02d},{100 + d}" for d in range(1, 31)] + ["2026-12-01,200"]
    f.write_text("\n".join(rows), encoding="utf-8")
    level, change = GprIndex.from_csv(f).level(datetime(2026, 12, 2, tzinfo=UTC).date())
    assert level == 200 and change is not None and change > 80
