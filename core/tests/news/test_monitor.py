"""T08 part C: the news monitor — breaking-news and shock pauses reach the risk gate, alerts are throttled,
the N5 forward-test log fills, and the event features use only data known at the time."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from app.news.headlines import Headline
from app.news.monitor import NewsMonitor, NewsSettings, NewsStore
from app.news.risk import EventRiskFilter
from app.news.tagger import HeadlineTagger
from tests.news.test_shock import calm_market

NOW = datetime(2026, 11, 3, 14, 0, tzinfo=UTC)
WATCHED = ["XAUUSD.m", "XAGUSD.m", "EURUSD.m", "US500"]


class Clock:
    def __init__(self, t: datetime) -> None:
        self.t = t

    def __call__(self) -> datetime:
        return self.t


def _monitor(clock: Clock, prices: dict[str, float] | None = None, **kw: Any) -> tuple[NewsMonitor, list[tuple[str, str]]]:  # fmt: skip
    sent: list[tuple[str, str]] = []
    risk = EventRiskFilter(calendar=None, mode=lambda: "approve")
    risk.settings = risk.settings.model_copy(update={"require_calendar_for_fx_metals": False})
    mon = NewsMonitor(store=NewsStore(), tagger=HeadlineTagger(clock=clock), watched=lambda: WATCHED, risk=risk,
                      clock=clock, notify=lambda e, text, d: sent.append((e, text)),
                      price=lambda s: (prices or {}).get(s), **kw)  # fmt: skip
    return mon, sent


def _h(title: str, at: datetime, source: str = "Reuters", url: str | None = None) -> Headline:
    return Headline(title=title, source=source, published=at, url=url or f"https://example.com/{hash(title)}")


def test_breaking_news_pauses_the_market_and_its_relatives_in_the_risk_gate() -> None:
    clock = Clock(NOW)
    mon, sent = _monitor(clock)
    out = asyncio.run(
        mon.ingest([_h("Fed unexpectedly cuts rates by 50 basis points in emergency move", NOW)])
    )
    assert out and out[0][1].importance >= 4 and {"EURUSD", "XAUUSD"} & set(out[0][1].assets)
    assert mon.risk is not None
    blk = mon.risk.is_blocked("EURUSD.m", NOW + timedelta(minutes=5))
    assert blk.blocked and blk.reason.startswith("Paused 20 min after breaking news")
    assert not mon.risk.is_blocked("EURUSD.m", NOW + timedelta(minutes=21)).blocked
    assert sent and sent[0][0] == "breaking" and "paused for 20 min" in sent[0][1]
    assert "prediction" not in sent[0][1].lower()


def test_old_or_minor_headlines_do_not_pause() -> None:
    clock = Clock(NOW)
    mon, sent = _monitor(clock)
    asyncio.run(mon.ingest([_h("Fed unexpectedly cuts rates by 50 basis points", NOW - timedelta(hours=3)),
                            _h("Company opens new office in Denver", NOW)]))  # fmt: skip
    assert mon.risk is not None and not mon.risk.is_blocked("EURUSD.m", NOW).blocked
    assert not sent


def test_the_same_story_from_three_outlets_is_one_item_and_one_alert() -> None:
    clock = Clock(NOW)
    mon, sent = _monitor(clock)
    asyncio.run(
        mon.ingest([_h("ECB raises interest rates by 25 basis points", NOW, "Reuters", "https://a/1")])
    )
    asyncio.run(mon.ingest([_h("ECB raises interest rates by 25 basis points", NOW + timedelta(minutes=2), "AP", "https://b/2"),
                            _h("ECB raises interest rates by 25 bps", NOW + timedelta(minutes=3), "CNBC", "https://c/3")]))  # fmt: skip
    items = mon.recent()
    assert len(items) == 1 and set(items[0]["sources"]) == {"Reuters", "AP", "CNBC"}
    assert len([e for e, _ in sent if e == "breaking"]) <= 1


def test_alerts_are_throttled_to_one_per_market_per_ten_minutes() -> None:
    clock = Clock(NOW)
    mon, sent = _monitor(clock)
    assert mon._alert("XAUUSD", "shock", "a", {}) and not mon._alert("XAUUSD", "shock", "b", {})
    assert mon._alert("EURUSD", "shock", "c", {})
    clock.t += timedelta(minutes=10)
    assert mon._alert("XAUUSD", "shock", "d", {})
    assert [t for _, t in sent] == ["a", "c", "d"]


def test_a_shock_pauses_silver_too_and_shows_in_why() -> None:
    bars = calm_market(1, seed=3, start=NOW - timedelta(days=1))
    clock = Clock(bars[-1].ts_close)
    mon, sent = _monitor(clock)
    for b in bars:
        mon.on_bar("XAUUSD.m", b)
    sent.clear()
    mon._last_alert.clear()  # the warm-up ran with a frozen clock
    last = bars[-1]
    jump = last.model_copy(update={"ts_open": last.ts_close, "ts_close": last.ts_close + timedelta(minutes=1),
                                   "open": last.close, "close": last.close * Decimal("1.01"),
                                   "high": last.close * Decimal("1.01"), "spread": Decimal("2.0"),
                                   "tick_volume": 400})  # fmt: skip
    clock.t = jump.ts_close
    assert mon.on_bar("XAUUSD.m", jump) is not None
    assert mon.risk is not None
    assert mon.risk.is_blocked("XAGUSD.m", clock.t + timedelta(minutes=1)).blocked  # related market
    assert not mon.risk.is_blocked("EURUSD.m", clock.t + timedelta(minutes=1)).blocked
    why = mon.why("XAUUSD.m")
    assert why["shock"] and why["shock"]["text"].startswith("Unusual move in XAUUSD.m: +1.00% in 1 minute")
    assert sent and sent[0][0] == "shock" and "XAGUSD.m" in sent[0][1]
    assert mon.features("XAGUSD.m", clock.t)["shock_active"] is True


def test_n5_log_fills_returns_at_each_horizon_and_marks_missed_ones() -> None:
    clock = Clock(NOW)
    prices = {"XAUUSD.m": 2400.0}
    mon, _ = _monitor(clock, prices)
    asyncio.run(mon.ingest([_h("Gold rallies as Middle East tensions escalate", NOW - timedelta(hours=2))]))
    row = mon.store.db.execute("select symbol, price, direction from n5").fetchone()
    assert row[0] == "XAUUSD" and row[1] == 2400.0
    clock.t = NOW + timedelta(minutes=16)
    prices["XAUUSD.m"] = 2424.0
    assert mon.fill_returns() == 1
    clock.t = NOW + timedelta(days=2)  # app was closed through the 1-hour and 1-day marks
    mon.fill_returns()
    r15, r1h, r1d = mon.store.db.execute("select r15m, r1h, r1d from n5").fetchone()
    assert abs(r15 - 0.01) < 1e-9 and r1h == "missed" and r1d == "missed"


def test_features_use_only_headlines_known_at_the_time() -> None:
    clock = Clock(NOW)
    mon, _ = _monitor(clock)
    asyncio.run(mon.ingest([_h("Gold surges to record as Middle East conflict escalates", NOW - timedelta(minutes=30)),
                            _h("Gold surges again as conflict widens", NOW + timedelta(minutes=30))]))  # fmt: skip
    f = mon.features("XAUUSD.m", NOW)
    assert sum(f["headline_count_1h"].values()) == 1 and f["news_sentiment_1h"] > 0
    assert f["minutes_to_next_tier1"] is None and f["shock_active"] is False


def test_a_failing_source_never_stops_the_others() -> None:
    class Bad:
        name, every = "bad", timedelta(minutes=1)

        async def fetch(self, since: datetime) -> list[Headline]:
            raise OSError("feed down")

    class Good:
        name, every = "good", timedelta(minutes=1)

        async def fetch(self, since: datetime) -> list[Headline]:
            return [_h("BoE holds Bank Rate at 4%", NOW)]

    clock = Clock(NOW)
    mon, _ = _monitor(clock, sources=[Bad(), Good()])
    assert len(asyncio.run(mon.poll())) == 1
    st = mon.status()
    assert {s["name"]: s["error"] for s in st["sources"]} == {"bad": "OSError: feed down", "good": None}
    assert mon.due() == []  # both polled; next poll after their interval


def test_settings_round_trip(tmp_path: Any) -> None:
    p = tmp_path / "news.json"
    NewsSettings(gdelt=True, pause_minutes=30).save(p)
    assert NewsSettings.load(p).gdelt and NewsSettings.load(p).pause_minutes == 30
    p.write_text("not json", encoding="utf-8")
    assert NewsSettings.load(p) == NewsSettings()  # a broken file falls back to safe defaults
