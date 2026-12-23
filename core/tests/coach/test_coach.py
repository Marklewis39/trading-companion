"""T30: glossary and lessons content, behaviour detectors on synthetic journals, debriefs, coach report, progress."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.coach import (
    CHALLENGES,
    CONTENT_DIR,
    LearnStore,
    banned_phrases,
    coach_report,
    flags,
    glossary,
    grade,
    lesson,
    lesson_for,
    lessons,
    make_debrief,
)
from app.coach.content import parse_lesson
from app.coach.recovery import recovery
from app.domain import Side
from app.journal.trades import SignalRecord, TradeJournal, TradeRecord

T0 = datetime(2026, 12, 7, 8, 0, tzinfo=UTC)  # a Monday
REPO = Path(__file__).resolve().parents[3]


def trade(i: int, net: float, *, opened: datetime | None = None, hold_h: float = 2.0, lots: str = "0.10",
          risk: str = "10", stop: str | None = "1.0950", target: str | None = "1.1100", exit_: str | None = None,
          **kw: Any) -> TradeRecord:  # fmt: skip
    o = opened or T0 + timedelta(hours=4 * i)
    ex = exit_ or (target if net > 0 else stop) or "1.1000"
    return TradeRecord(position_id=f"p{i}", symbol="EURUSD", side=Side.BUY, opened_at=o,
                       closed_at=o + timedelta(hours=hold_h), lots=Decimal(lots), entry=Decimal("1.1000"),
                       planned_stop=Decimal(stop) if stop else None, planned_target=Decimal(target) if target else None,
                       exit=Decimal(ex), planned_risk=Decimal(risk), planned_r=Decimal(2), gross=Decimal(str(net)),
                       net=Decimal(str(net)), **kw)  # fmt: skip


# ---------------------------------------------------------------- content


def test_glossary_covers_the_spec_terms_in_one_sentence() -> None:
    g = glossary()
    for k in ("pip", "lot", "spread", "stop_loss", "take_profit", "margin", "leverage", "r_multiple", "drawdown",
              "volatility", "trend", "range", "support_resistance", "news_event", "swap"):  # fmt: skip
        assert k in g, k
    ids = {x.id for x in lessons()}
    for t in g.values():
        assert t.short.endswith(".") and t.short.count(". ") == 0 and len(t.short) <= 160, t.key
        assert t.lesson is None or t.lesson in ids, t.key


def test_lessons_in_order_with_valid_quizzes() -> None:
    ls = lessons()
    assert [x.order for x in ls] == list(range(1, 12))
    assert ls[0].title == "What moves prices" and ls[9].id == "psychology"
    for x in ls:
        assert 3 <= x.minutes <= 5 and x.takeaway and len(x.quiz) >= 2 and len(x.body.split()) >= 150
        assert "answer" not in str(x.public()["quiz"])
    assert lesson_for("revenge") is not None and lesson_for("stop_moved") == lesson("psychology")
    with pytest.raises(ValueError):
        parse_lesson("no front matter")


def test_lessons_match_the_bots_own_rules() -> None:
    from app.domain.risk import HARD_MAX_RISK_PER_TRADE, RiskSettings, beginner_settings

    s, risk = RiskSettings(), lesson("risk-per-trade")
    assert risk is not None
    assert f"{s.risk_per_trade:.1%}" in risk.body and f"{beginner_settings().risk_per_trade:.2%}" in risk.body
    assert f"{HARD_MAX_RISK_PER_TRADE:.0%}" in risk.body and f"{s.daily_loss_lock:.0%} loss" in risk.body
    stops = lesson("stops-and-targets")
    assert stops is not None and f"{s.min_reward_risk}R" in stops.body
    costs = lesson("orders-and-spreads")
    assert costs is not None and f"{s.max_cost_to_reward:.0%}" in costs.body


def test_no_profit_promises_anywhere() -> None:
    """Banned phrases ("guaranteed", "risk-free", "can't lose") in content, the core's texts and the panel."""
    assert banned_phrases("This is guaranteed profit") == ["guaranteed"]
    assert banned_phrases("A risk-free way") and banned_phrases("you can't lose")
    assert banned_phrases("Simulations are estimates, not guarantees.") == []
    assert banned_phrases("nothing is guaranteed") == []
    files = [*CONTENT_DIR.rglob("*.md"), *CONTENT_DIR.rglob("*.yaml"), *(REPO / "core" / "app").rglob("*.py"),
             *(REPO / "desktop" / "src").rglob("*.tsx"), *(REPO / "desktop" / "src").rglob("*.ts")]  # fmt: skip
    files = [f for f in files if "test" not in f.name and f.name != "content.py"]
    assert len(files) > 50
    hits = {str(f.relative_to(REPO)): banned_phrases(f.read_text(encoding="utf-8")) for f in files}
    assert not {k: v for k, v in hits.items() if v}


# ---------------------------------------------------------------- behaviour detectors


def test_revenge_trade_detected() -> None:
    loss = trade(1, -10, opened=T0, hold_h=1)
    revenge = trade(2, -15, opened=T0 + timedelta(hours=1, minutes=20), lots="0.20", risk="20")
    calm = trade(3, 12, opened=T0 + timedelta(hours=5), lots="0.10")
    late = trade(
        4, -10, opened=T0 + timedelta(hours=9), lots="0.30", risk="30"
    )  # 2 h after a loss: not revenge
    f = {x.kind: x for x in flags([loss, revenge, calm, late])}
    assert f["revenge"].trades == ["p2"] and f["revenge"].lesson == "psychology"
    assert "revenge" not in {x.kind for x in flags([loss, calm])}


def test_moved_stop_and_lost_more_than_planned() -> None:
    moved = trade(1, -25, exit_="1.0925", tags={"stop_moved": "wider"})
    gap = trade(2, -14, exit_="1.0930")
    fine = trade(3, -10)
    f = {x.kind: x for x in flags([moved, gap, fine])}
    assert f["stop_moved"].trades == ["p1"] and f["lost_more_than_planned"].trades == ["p2"]


def test_overtrading_and_holding_losers() -> None:
    day = [trade(i, 5 if i % 2 else -5, opened=T0 + timedelta(minutes=30 * i), hold_h=0.2) for i in range(9)]
    f = {x.kind: x for x in flags(day, daily_limit=6)}
    assert (
        "overtrading" in f and len(f["overtrading"].trades) == 9 and "2026-12-07 (9)" in f["overtrading"].text
    )
    assert "overtrading" not in {x.kind for x in flags(day[:5], daily_limit=6)}
    usual = [trade(i, 5, opened=T0 + timedelta(days=i)) for i in range(6)]
    burst = [trade(100 + i, 5, opened=T0 + timedelta(days=7, minutes=10 * i)) for i in range(8)]
    assert "overtrading" in {x.kind for x in flags(usual + burst)}  # no limit: 3x the usual day
    hold = [trade(i, 10, hold_h=1) for i in range(5)] + [trade(10 + i, -10, hold_h=6) for i in range(5)]
    hl = next(x for x in flags(hold) if x.kind == "holding_losers")
    assert "6.0 hours" in hl.text and "1.0" in hl.text
    assert "holding_losers" not in {x.kind for x in flags(hold[:4] + hold[5:9])}  # fewer than 5 of each


# ---------------------------------------------------------------- debriefs


def test_debrief_plan_vs_reality_stop_market_and_one_lesson() -> None:
    win = trade(
        1, 20, mfe=Decimal("0.0120"), mae=Decimal("0.0020"), predicted_p_target=0.42, tags={"venue": "paper"}
    )
    d = make_debrief(win)
    assert d.outcome == "target" and d.r == pytest.approx(2.0) and d.venue == "paper"
    assert (
        "42% chance to reach the target first" in d.plan_vs_reality
        and "the target was reached" in d.plan_vs_reality
    )
    assert "2.4R in the trade's favour" in d.market and "0.4R" in d.market
    assert (
        d.lesson_id == "reading-the-odds"
        and d.lesson_text
        and d.headline.startswith("Target reached: BUY EURUSD")
    )
    no_stop = make_debrief(trade(2, -30, stop=None, exit_="1.0970"))
    assert no_stop.lesson_id == "stops-and-targets" and "No stop" in no_stop.stop
    moved = make_debrief(trade(3, -25, exit_="1.0925", tags={"stop_moved": "wider"}))
    assert moved.flags[0] == "stop_moved" and moved.lesson_id == "psychology"
    prev = trade(4, -10, opened=T0, hold_h=1)
    rv = make_debrief(trade(5, -20, opened=T0 + timedelta(minutes=80), lots="0.25", risk="25"), [prev])
    assert "revenge" in rv.flags and rv.lesson_id == "risk-per-trade"
    surprise = make_debrief(trade(6, -10, predicted_p_target=0.8))
    assert "odds_surprise" in surprise.flags and "says little" in surprise.plan_vs_reality
    for x in (d, no_stop, moved, rv, surprise):
        assert x.lesson_text.count(". ") <= 1  # one short lesson, no lecture


async def test_debrief_written_within_5_seconds_of_the_close(tmp_path: Path) -> None:
    from app.domain import AutonomyLevel
    from tests.execution.test_execution import TUE, broker, buy_eur, engine, flat_bar

    live = broker()
    e = await engine(tmp_path, AutonomyLevel.AUTO, live=live)
    e.journal = TradeJournal(tmp_path / "state.db")
    await e.submit(buy_eur(p_target=0.4))
    live.feed_bar("EURUSD", flat_bar(TUE + timedelta(minutes=1), "1.07800"))  # touches the stop
    t = time.perf_counter()
    await e.reconcile()
    assert time.perf_counter() - t < 5
    (tr,) = e.journal.trades()
    (d,) = e.journal.debriefs()
    assert (
        d["position_id"] == tr.position_id and d["outcome"] == "stop" and "40% chance" in d["plan_vs_reality"]
    )
    assert tr.tags["origin"] and "risk_pct" in tr.tags and "stop_moved" not in tr.tags
    assert e.journal.debrief(tr.position_id) == d


# ---------------------------------------------------------------- coach report and progress


def test_weekly_coach_report() -> None:
    now = T0 + timedelta(days=6)
    ts = [trade(i, 20 if i % 3 == 0 else -10, opened=T0 + timedelta(hours=5 * i)) for i in range(12)]
    ts.append(trade(50, -25, opened=T0 + timedelta(days=5), exit_="1.0925", tags={"stop_moved": "wider"}))
    sig = [SignalRecord(id=f"s{i}", at=T0 + timedelta(hours=i), symbol="EURUSD", side=Side.BUY, taken=False,
                        reasons=[f"Spread {i}.2 is more than 15% of the stop"]) for i in range(4)]  # fmt: skip
    r = coach_report(ts, sig, now=now, daily_limit=6)
    assert r["trades"] == 13 and r["breakeven"] == pytest.approx(1 / 3, abs=0.05)
    assert "you need about" in r["text"] and r["average_r"] is not None
    assert r["rule_breaks"] >= 1 and r["focus"].startswith("Next week, leave every stop")
    assert r["lesson"] == "psychology" and r["rejected"][0]["count"] == 4
    empty = coach_report([], now=now)
    assert "No trades closed" in empty["text"] and empty["focus"]


def test_lessons_unlock_in_order_or_when_suggested() -> None:
    st = LearnStore()
    p = st.path()
    assert p[0]["unlocked"] and not p[1]["unlocked"]
    ls = lessons()[0]
    g = grade(ls, [q.answer for q in ls.quiz])
    assert g["score"] == 1 and g["passed"]
    assert not grade(ls, [])["passed"]
    st.record_quiz(ls.id, g["score"], T0)
    p = st.path()
    assert p[0]["done"] and p[1]["unlocked"] and not p[2]["unlocked"]
    st.suggest("psychology", "Revenge trade on Tuesday", T0)
    p = st.path()
    assert p[9]["unlocked"] and p[9]["suggested"] == "Revenge trade on Tuesday"
    st.record_quiz(ls.id, 0.0, T0 + timedelta(hours=1))  # a worse retry keeps the pass
    assert st.passed()[ls.id] == 1


def test_paper_challenges() -> None:
    st = LearnStore()
    assert {c.id for c in CHALLENGES} == {x["id"] for x in st.challenges([])}
    st.start("careful-ten", T0)
    st.start("plan-first", T0)
    good = [
        trade(i, 10, tags={"venue": "paper", "risk_pct": "0.0050", "origin": "planner"}) for i in (0, 1, 3, 4)
    ]
    big = trade(2, 10, tags={"venue": "paper", "risk_pct": "0.0200"})
    real = trade(11, 10, tags={"venue": "live", "risk_pct": "0.0050"})
    c = {x["id"]: x for x in st.challenges([*good[:2], big, *good[2:], real])}
    assert c["careful-ten"]["progress"] == 2  # the 2% trade restarts the count; real trades never count
    assert c["plan-first"]["progress"] == 4 and not c["calm-after-loss"]["started"]
    with pytest.raises(KeyError):
        st.start("double-or-nothing", T0)
    assert all("risk" not in x.title.lower() or "1%" in x.rules for x in CHALLENGES)
    assert not re.search(r"reward|prize|bonus", " ".join(x.rules for x in CHALLENGES), re.IGNORECASE)


# ---------------------------------------------------------------- recovery sizing


@pytest.mark.parametrize(
    ("nets", "losses", "to_recover"),
    [
        ([], 0, None),
        ([30, -10], 0, None),  # one loss is not a run
        ([-10, 5, -10], 0, None),  # nor are two losses with a win between them
        ([30, -10, -10], 2, "20"),
        ([30, -10, 0, -10], 2, "20"),  # break-even does not end the run
        ([30, -10, -10, 15], 2, "5"),  # a win that has not earned it all back
        ([30, -10, -10, 20], 0, None),  # recovered: back to normal
        (
            [-10, -10, 5, -10, -10, -10],
            3,
            "45",
        ),  # a second run before recovery: from the first starting point
        ([-10, -10, 25, -5, -5], 2, "10"),  # a new run after recovery starts afresh
    ],
)
def test_recovery_sizing_lasts_until_the_loss_is_earned_back(
    nets: list[float], losses: int, to_recover: str | None
) -> None:
    r = recovery([trade(i, n) for i, n in enumerate(nets)][::-1], Decimal("0.005"))  # any order
    if to_recover is None:
        assert r is None
        return
    assert r is not None and (r.losses, r.to_recover, r.advised) == (
        losses,
        Decimal(to_recover),
        Decimal("0.0025"),
    )
    text = r.to_dict("USD")["text"]
    assert "0.25% per trade instead of 0.5%" in text and not banned_phrases(text)
