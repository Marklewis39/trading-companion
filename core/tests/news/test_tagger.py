"""T08 part C: the headline tagger. Keyword rules on a 200-headline fixture; the Claude path through a fake
completer (no network); strict schema checks with a keyword fallback; privacy of the outgoing payload; cost cap."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.news.headlines import Headline
from app.news.tagger import (
    SCHEMA,
    Category,
    HeadlineTagger,
    LlmError,
    Tag,
    keyword_tag,
    llm_payload,
)

WATCHED = ["XAUUSD.m", "EURUSD.m", "GBPUSD.m", "USDJPY.m", "US30.m", "BTCUSD.m", "USOIL.m"]
ROWS = json.loads((Path(__file__).parent / "fixtures" / "headlines.json").read_text(encoding="utf-8"))
HEADLINES = [
    Headline(title=r["title"], source=r["source"], url=r["url"], published=r["published"]) for r in ROWS
]


def _correct(r: dict[str, Any], t: Tag) -> bool:
    return t.category.value == r["category"] and set(r["assets"]) <= set(t.assets)


def test_keyword_rules_tag_central_bank_and_macro_headlines() -> None:
    assert len(ROWS) == 200
    scored = [(r, keyword_tag(h, WATCHED)) for r, h in zip(ROWS, HEADLINES, strict=True)]
    core = [_correct(r, t) for r, t in scored if r["category"] in ("central_bank", "macro_data")]
    assert len(core) == 100 and sum(core) / len(core) >= 0.8
    assert sum(_correct(r, t) for r, t in scored) / 200 >= 0.8  # every category together


def test_keyword_rules_give_the_typical_reaction() -> None:
    t0 = datetime(2026, 12, 16, tzinfo=UTC)
    hike = keyword_tag(Headline(title="Federal Reserve raises interest rates by 25 basis points", source="AP",
                                published=t0), WATCHED)  # fmt: skip
    assert hike.category is Category.CENTRAL_BANK and hike.importance == 5
    d = {x.asset: x.direction.value for x in hike.direction_hint}
    assert d["EURUSD"] == "down" and d["USDJPY"] == "up" and d["XAUUSD"] == "down"
    jobs = keyword_tag(Headline(title="US unemployment rate unexpectedly rises to 4.3%", source="WSJ",
                                published=t0), WATCHED)  # fmt: skip
    assert {x.asset: x.direction.value for x in jobs.direction_hint}["EURUSD"] == "up"  # bad for the dollar
    war = keyword_tag(Headline(title="Missile strike hits oil facility in the Gulf", source="Reuters",
                               published=t0), WATCHED)  # fmt: skip
    assert war.importance == 4 and {x.asset: x.direction.value for x in war.direction_hint}["XAUUSD"] == "up"
    assert "BTCUSD" not in hike.assets  # a Fed headline is not a bitcoin headline


def _fake_claude(calls: list[dict[str, Any]], bad: bool = False) -> Any:
    def complete(system: str, user: str, schema: dict[str, Any]) -> tuple[str, int, int]:
        body = json.loads(user)
        calls.append({"system": system, "user": body, "schema": schema})
        if bad:
            return json.dumps({"items": [{"i": 0, "assets": ["XAUUSD"]}]}), 500, 50  # missing fields
        items = []
        for h in body["headlines"]:  # answer like the model would, with the keyword tags as stand-in content
            t = keyword_tag(
                Headline(title=h["title"], source=h["source"], published=datetime.now(UTC)), WATCHED
            )
            items.append(
                {"i": h["i"], **t.model_dump(mode="json", exclude={"method"})}
                | {"assets": [*t.assets, "DOGEUSD"]}
            )
        return json.dumps({"items": items}), 3000, 1500

    return complete


def test_claude_tagging_is_schema_checked_batched_and_cached() -> None:
    calls: list[dict[str, Any]] = []
    tagger = HeadlineTagger(completer=_fake_claude(calls))
    tags = tagger.tag(HEADLINES, WATCHED)
    assert len(tags) == 200 and all(isinstance(t, Tag) and t.method == "claude" for t in tags)
    assert len(calls) == 10  # batches of 20
    assert all("DOGEUSD" not in t.assets for t in tags)  # names outside the watched list are dropped
    assert calls[0]["schema"] is SCHEMA and SCHEMA["additionalProperties"] is False
    tagger.tag(HEADLINES[:5], WATCHED)
    assert len(calls) == 10  # cached by URL hash: no second call
    assert tagger.spent_today() == pytest.approx(10 * (3000 * 0.10 + 1500 * 0.50) / 1e6)  # about 1 cent


def test_bad_answers_fall_back_to_keyword_rules() -> None:
    calls: list[dict[str, Any]] = []
    tagger = HeadlineTagger(completer=_fake_claude(calls, bad=True))
    tags = tagger.tag(HEADLINES[:3], WATCHED)
    assert [t.method for t in tags] == ["keywords"] * 3 and "keyword rules" in tagger.last_error

    def down(system: str, user: str, schema: dict[str, Any]) -> tuple[str, int, int]:
        raise LlmError("Could not reach the Anthropic API")

    t2 = HeadlineTagger(completer=down)
    assert t2.tag(HEADLINES[3:4], WATCHED)[0].method == "keywords"
    assert t2.last_error.startswith("Could not reach")


def test_daily_cost_cap_switches_to_keyword_rules() -> None:
    calls: list[dict[str, Any]] = []
    tagger = HeadlineTagger(completer=_fake_claude(calls), daily_cap_usd=0.0005)
    tags = tagger.tag(HEADLINES[:60], WATCHED)
    assert len(calls) < 3 and tags[-1].method == "keywords"
    assert "budget" in tagger.last_error


def test_only_headline_source_and_watched_list_leave_the_app() -> None:
    """Privacy: the outgoing payload holds no account id, balance, position or anything else about the user."""
    h = Headline(title="Fed raises rates", source="AP", url="https://secret.example/acct-5550123?balance=10234",
                 published=datetime(2026, 12, 16, tzinfo=UTC), summary="Account 5550123 balance 10,234.56",
                 symbols=["SPY"])  # fmt: skip
    payload = llm_payload([h], WATCHED)
    assert set(payload) == {"watched_assets", "headlines"}
    assert set(payload["headlines"][0]) == {"i", "title", "source"}
    text = json.dumps(payload)
    for leak in ("5550123", "10234", "10,234", "balance", "secret.example", "SPY", ".m"):
        assert leak not in text
    calls: list[dict[str, Any]] = []
    HeadlineTagger(completer=_fake_claude(calls)).tag([h], WATCHED)
    sent = json.dumps(calls[0]["user"]) + calls[0]["system"]
    assert "5550123" not in sent and "balance" not in sent.lower()


def test_a_central_banks_own_feed_tags_only_its_currency() -> None:
    h = Headline(title="Flow of Funds Accounts (3rd Quarter 2026, Preliminary Figures)", source="BoJ",
                 published=datetime.now(UTC))  # fmt: skip
    assert keyword_tag(h, ["XAUUSD", "EURUSD", "US30", "USDJPY"]).assets == ["USDJPY"]
    assert keyword_tag(h, ["XAUUSD", "EURUSD", "US30"]).assets == []
