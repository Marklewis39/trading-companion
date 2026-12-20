"""T08 parts B, D and E through the API: the news gate is wired into the risk manager, the calendar rule fails
closed in Approve/Auto but only warns in Suggest, and the dashboard shows headlines, shocks and the 7-day strip
with no-trade windows."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

from app.api.newsfeed import attach_news, sources_for
from app.api.vault import CredentialKind
from app.domain import AutonomyLevel
from app.news.calendar import Calendar
from app.news.events import EconomicEvent, Impact, Tier
from app.news.headlines import Headline
from app.news.monitor import NewsSettings
from app.news.risk import EventRiskFilter

from .test_panel import TUESDAY, P


class FakeCalendar:
    name = "test"

    def __init__(self, events: list[EconomicEvent]) -> None:
        self.ev = events

    async def events(self, start: datetime, end: datetime) -> list[EconomicEvent]:
        return [e for e in self.ev if start <= e.time_utc < end]


def _cpi(at: datetime) -> EconomicEvent:
    return EconomicEvent(source="test", value_id="cpi1", event_id="cpi", time_utc=at, country="US", currency="USD",
                         title="CPI m/m", impact=Impact.HIGH, tier=Tier.ONE, forecast=0.3, unit="%")  # fmt: skip


def _with_calendar(panel: P, events: list[EconomicEvent]) -> None:
    plans = panel.core.plans
    plans.calendar = Calendar(FakeCalendar(events), now=plans.clock)
    asyncio.run(plans.calendar.refresh())
    attach_news(plans, panel.core.engine.data_dir, panel.core.vault, panel.core.bus, network=False)


def test_the_news_gate_is_the_risk_managers_news_check(panel: P) -> None:
    gate = panel.core.engine.risk.news
    assert isinstance(gate, EventRiskFilter) and gate.mode is not None and gate.mode() == "paper"
    assert panel.core.plans.news is not None and panel.core.plans.news.risk is gate


def test_no_calendar_blocks_forex_in_approve_mode_but_only_warns_in_suggest(panel: P) -> None:
    plans, perms = panel.core.plans, panel.core.engine.permissions
    perms.set_account_mode(AutonomyLevel.SUGGEST, TUESDAY)
    assert plans.news_block("EURUSD.m") is None
    assert (
        panel.get("/v1/news")["calendar_warning"] == "News calendar unavailable — check for events yourself."
    )
    perms.set_account_mode(AutonomyLevel.APPROVE, TUESDAY, typed_phrase=None)
    why = plans.news_block("EURUSD.m")
    assert why and "paused for safety" in why
    assert plans.news_block("BTCUSD") is None  # crypto trades around the clock: no calendar rule


def test_calendar_window_skips_ideas_and_shows_in_the_seven_day_strip(panel: P) -> None:
    _with_calendar(panel, [_cpi(TUESDAY + timedelta(minutes=10))])
    plans = panel.core.plans
    why = plans.news_block("EURUSD.m")
    assert why == "US CPI m/m in 10 min" or (why and "CPI" in why and "10 min" in why)
    idea = {"id": "trend_pullback", "skipped": None}
    plans.news_skip(idea, "EURUSD.m")
    assert idea["skipped"].startswith("Skipped: ") and "CPI" in idea["skipped"] and idea["news"] is True
    m = panel.get("/v1/markets/EURUSD")
    assert m["paused"] and m["upcoming"] and m["upcoming"][0]["title"] == "CPI m/m"
    up = m["upcoming"][0]
    assert up["no_trade_from"] < up["time_utc"] < up["no_trade_until"]
    assert panel.get("/v1/markets/EURUSD/events?days=7")[0]["no_trade_until"] == up["no_trade_until"]
    plans.clock = lambda: TUESDAY + timedelta(hours=2)  # the window has passed: the odds-check reason returns
    plans.engine.risk.news.calendar._now = plans.clock  # type: ignore[union-attr]
    plans.news_skip(idea, "EURUSD.m")
    assert idea["skipped"] is None and idea["news"] is False


def test_event_sensitive_strategy_is_paused_two_hours_around_tier_one_news(panel: P) -> None:
    _with_calendar(panel, [_cpi(TUESDAY + timedelta(minutes=90))])
    gate = panel.core.engine.risk.news
    gate.event_sensitive = {"breakout"}
    plans = panel.core.plans
    assert plans.news_block("EURUSD.m", "trend_pullback") is None
    why = plans.news_block("EURUSD.m", "breakout")
    assert why and why.startswith("Paused: strategy 'breakout' does badly around big news")


def test_headlines_and_shock_flag_in_why_is_it_moving(panel: P) -> None:
    mon = panel.core.plans.news
    h = Headline(title="ECB unexpectedly raises interest rates by 50 basis points", source="Reuters",
                 url="https://example.com/ecb", published=TUESDAY - timedelta(minutes=5))  # fmt: skip
    asyncio.run(mon.ingest([h]))
    m = panel.get("/v1/markets/EURUSD")
    assert m["headlines"] and m["headlines"][0]["title"].startswith("ECB")
    assert all("prediction" not in str(x).lower() for x in m["headlines"])
    assert any(s.startswith("In the news: 'ECB") for s in m["why"])
    n = panel.get("/v1/news?hours=24")
    assert n["headlines"][0]["typical_reaction"] is not None and n["status"]["tagger"] in (
        "keyword rules",
        "claude",
    )
    f = panel.get("/v1/news/features/EURUSD")
    assert f["headline_count_1h"] and "shock_active" in f


def test_news_settings_are_validated_saved_and_keys_stay_write_only(panel: P) -> None:
    s = panel.get("/v1/news/settings")
    assert s["settings"]["central_banks"] is True and s["settings"]["gdelt"] is False and s["keys"] == []
    body = s["settings"] | {"pause_minutes": 25, "cryptopanic": True}
    r = panel.c.put("/v1/news/settings", headers=panel.h, json=body)
    assert r.status_code == 200, r.text
    assert r.json()["settings"]["pause_minutes"] == 25
    assert any("CryptoPanic" in n for n in r.json()["status"]["notes"])  # switched on, but no token saved
    assert NewsSettings.load(panel.core.engine.data_dir / "news_settings.json").pause_minutes == 25
    bad = panel.c.put("/v1/news/settings", headers=panel.h, json=body | {"pause_minutes": 90})
    assert bad.status_code == 422
    r = panel.c.post("/v1/credentials", headers=panel.h,
                     json={"kind": "cryptopanic_token", "label": "CryptoPanic", "value": "test-token-123"})  # fmt: skip
    assert r.status_code in (200, 201), r.text
    assert "test-token-123" not in panel.c.get("/v1/news/settings", headers=panel.h).text
    assert panel.get("/v1/news/settings")["keys"] == ["cryptopanic_token"]
    srcs, missing = sources_for(NewsSettings(central_banks=False, cryptopanic=True), panel.core.vault)
    assert [x.name for x in srcs] == ["CryptoPanic"] and not missing
    assert panel.core.vault.latest(CredentialKind.ALPACA_KEY_ID) is None
