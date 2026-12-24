from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from app.domain import AutonomyLevel, Bar, Side
from app.journal import (
    AuditLog,
    AuditType,
    Kind,
    Notification,
    Notifier,
    RemoteApprovalRefused,
    RemoteApprovals,
    SignalRecord,
    TradeJournal,
    TradeRecord,
    by,
    green_but_bad,
    idea_outcome,
    r_distribution,
    redact,
    reject_reasons,
    replay_skipped,
    stats,
    stop_discipline,
    weekly_review,
)
from app.risk import TradeRequest
from tests.execution.test_execution import TUE, broker, buy_eur, engine
from tests.factories import flat_bar

# ---------------------------------------------------------------- audit log


def test_hash_chain_detects_a_modified_or_deleted_row(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "state.db")
    for i in range(5):
        log.append(AuditType.SETTING_CHANGED, "risk_changed", {"field": "risk_per_trade", "to": str(i)})
    assert log.verify() is None
    log.db.execute("update audit_events set body = replace(body, '\"3\"', '\"9\"') where id = 4")
    log.db.commit()
    assert log.verify() == 4
    log2 = AuditLog(tmp_path / "b.db")
    for i in range(4):
        log2.append(AuditType.FILL, "f", {"n": i})
    log2.db.execute("delete from audit_events where id = 2")
    log2.db.commit()
    assert log2.verify() == 3


def test_hash_chain_survives_reopening(tmp_path: Path) -> None:
    AuditLog(tmp_path / "s.db").append(AuditType.MODE_CHANGED, "m", {"to": "approve"})
    log = AuditLog(tmp_path / "s.db")
    log.append(AuditType.MODE_CHANGED, "m", {"to": "suggest"})
    assert log.verify() is None and len(log.events()) == 2


async def test_every_order_has_an_audit_chain_from_signal_to_close(tmp_path: Path) -> None:
    """Acceptance: signal → sent → fill → close, all findable by the order's id; the chain verifies."""
    live = broker()
    e = await engine(tmp_path, AutonomyLevel.AUTO, live=live)
    e.audit = log = AuditLog(tmp_path / "state.db")
    e.journal = TradeJournal(tmp_path / "state.db")
    o = await e.submit(buy_eur(p_win=0.55, p_win_by="s1_turtle"))
    skipped = await e.submit(TradeRequest(symbol="EURUSD", side=Side.BUY, stop=None))
    live.feed_bar("EURUSD", flat_bar(TUE + timedelta(minutes=1), "1.07800"))  # touches the stop, no gap
    await e.reconcile()
    chain = [ev["type"] for ev in log.events(client_order_id=o.client_order_id)]
    assert chain[0] == "SIGNAL_CREATED" and chain[-1] == "CLOSE"
    assert {"ORDER_SENT", "FILL"} <= set(chain)
    assert [ev["type"] for ev in log.events(client_order_id=skipped.client_order_id)] == [
        "SIGNAL_CREATED",
        "RISK_REJECTED",
    ]
    assert log.verify() is None
    # the journal has the closed trade (about -1R) and the skipped idea with its reason
    (t,) = e.journal.trades()
    assert t.realised_r is not None and Decimal("-1.05") < t.realised_r < Decimal("-0.95")
    assert t.predicted_p_win == 0.55 and t.tags["p_win_by"] == "s1_turtle"  # T27 checks it live
    (s,) = e.journal.signals(taken=False)
    assert s.id == skipped.client_order_id and "stop loss" in s.reasons[0]


def test_secrets_never_reach_the_audit_log(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Acceptance: scan the stored bytes and the JSON export for every secret."""
    caplog.set_level(logging.DEBUG)
    key, pw, token = "sk_live_9f8e7d6c5b4a", "hunter2-correct-horse", "123456:ABC-telegram-bot"
    log = AuditLog(tmp_path / "state.db")
    log.add_secret(key)
    log.append(
        AuditType.CONNECTOR_ERROR, "login_failed", {"password": pw, "message": f"bad request with key {key}"}
    )
    log.append(
        AuditType.SETTING_CHANGED, "notify", {"telegram": {"bot_token": token, "chat": "42"}, "API-Key": key}
    )
    log("order_rejected", {"client_order_id": "x", "headers": {"Authorization": f"Bearer {key}"}})
    out = tmp_path / "audit.json"
    log.export_json(out)
    log.db.close()
    for blob in ((tmp_path / "state.db").read_bytes(), out.read_bytes(), caplog.text.encode()):
        for secret in (key, pw, token):
            assert secret.encode() not in blob
    assert redact({"note": "fine", "pin": "1234"}) == {"note": "fine", "pin": "***"}


# ---------------------------------------------------------------- journal and analytics


def _t(i: int, net: str, risk: str = "100", strategy: str = "S1", symbol: str = "XAUUSD", session: str = "London",
       planned_r: str = "2", **kw: object) -> TradeRecord:  # fmt: skip
    opened = TUE + timedelta(hours=3 * i)
    return TradeRecord(position_id=f"P{i}", symbol=symbol, side=Side.BUY, strategy=strategy, opened_at=opened,
                       closed_at=opened + timedelta(hours=1), lots=Decimal("0.1"), entry=Decimal(1), exit=Decimal(1),
                       planned_risk=Decimal(risk), planned_r=Decimal(planned_r), gross=Decimal(net), net=Decimal(net),
                       session=session, **kw)  # type: ignore[arg-type]  # fmt: skip


def fixture_week() -> list[TradeRecord]:
    trades = []
    i = 0
    for net in ["200", "150", "-100", "210", "180", "-95", "220"]:  # gold trend, London: good
        trades.append(_t(i, net, tags={"zone": "OB"}))
        i += 1
    for net in ["-100", "-80", "-60", "-100", "-90"]:  # manual trades right after a loss: bad
        trades.append(_t(i, "-100", strategy="S1", symbol="EURUSD", session="New York"))
        i += 1
        trades.append(
            _t(i, net, strategy="manual", symbol="EURUSD", session="New York", tags={"zone": "FVG"})
        )
        i += 1
    trades.append(_t(i, "-160"))  # lost more than planned
    trades.append(_t(i + 1, "30", planned_r="3"))  # green but bad
    return trades


def test_stats_slices_and_r_checks() -> None:
    week = fixture_week()
    s = stats(week)
    assert s.n == len(week) and s.expectancy_r is not None
    groups = {g.key: g for g in by(week, "strategy")}
    assert groups["manual"].net == Decimal(-430) and groups["manual"].wins == 0
    assert {g.key for g in by(week, "tag:zone")} == {"OB", "FVG", "untagged"}
    assert [t.position_id for t in stop_discipline(week)] == ["P17"]
    assert [t.position_id for t in green_but_bad(week)] == ["P18"]
    dist = r_distribution(week)
    assert dist["-2..-1R"] == 1 and dist["0..1R"] == 1  # the -1.6R loss and the +0.3R early exit
    assert sum(dist.values()) == len(week)


def test_weekly_review_from_fixture_data() -> None:
    """Acceptance: the plain-language review is generated from fixture data."""
    sig = [SignalRecord(id=f"s{i}", at=TUE, symbol="EURUSD", side=Side.BUY, taken=False,
                        reasons=[f"Spread 0.000{i} is more than 20% of the stop"]) for i in range(1, 8)]  # fmt: skip
    sig += [SignalRecord(id="n1", at=TUE, symbol="XAUUSD", side=Side.SELL, taken=False, reasons=["News window: US CPI"],
                         outcome_if_taken="target")]  # fmt: skip
    text = weekly_review(fixture_week(), sig)
    assert "trades closed" in text
    assert "Best market: XAUUSD" in text
    assert "manual trades right after a loss" in text
    assert "1 trade lost more than planned" in text
    assert "1 winning trade closed far below plan" in text
    assert "Why I said no: Spread is more than of the stop x7" in text
    assert "1 skipped idea would have reached the target and 0 would have hit the stop first" in text
    assert reject_reasons(sig)[0][1] == 7
    assert weekly_review([]) == "No trades closed this week."


def test_small_samples_are_not_called_patterns() -> None:
    text = weekly_review([_t(0, "100"), _t(1, "-100", strategy="S2")])
    assert "Best strategy" not in text and "mostly luck" in text


def test_journal_annotate_and_export(tmp_path: Path) -> None:
    j = TradeJournal(tmp_path / "state.db")
    for t in fixture_week()[:3]:
        j.record_trade(t)
    t = j.annotate("P1", note="entered late", emotion="FOMO", tags={"rule_break": "chased"})
    assert (
        t.tags == {"zone": "OB", "rule_break": "chased"}
        and TradeJournal(tmp_path / "state.db").trades()[1].emotion == "FOMO"
    )
    j.set_note(j.trades()[0].position_id, "=1+1", TUE)
    assert j.export_csv(tmp_path / "trades.csv") == 3
    saved = (tmp_path / "trades.csv").read_bytes()
    assert saved.startswith(b"\xef\xbb\xbf") and b"'=1+1" in saved  # Excel reads it as text, not as a formula
    header, first, *_ = (tmp_path / "trades.csv").read_text(encoding="utf-8").splitlines()
    assert "realised_r" in header and first.startswith("P0,XAUUSD,buy,S1")


def test_audit_export_json(tmp_path: Path) -> None:
    log = AuditLog()
    log.append(AuditType.KILL_SWITCH, "kill", {"by": "user"})
    assert log.export_json(tmp_path / "a.json") == 1
    (row,) = json.loads((tmp_path / "a.json").read_text(encoding="utf-8"))
    assert row["type"] == "KILL_SWITCH" and len(row["hash"]) == 64


# ---------------------------------------------------------------- notifications


def test_quiet_hours_hold_routine_messages_but_not_urgent_ones() -> None:
    got: list[Notification] = []
    n = Notifier(
        [lambda x: got.append(x) is None], quiet_start=time(22), quiet_end=time(7), tz="Africa/Nairobi"
    )
    night = datetime(2026, 12, 8, 21, 0, tzinfo=UTC)  # 00:00 in Nairobi
    assert not n.notify(Kind.FILL, "Bought gold", "0.02 lots", night)
    assert n.notify(Kind.KILL_SWITCH, "Kill switch", "all trading stopped", night)
    assert [x.kind for x in got] == [Kind.KILL_SWITCH] and len(n.held) == 1
    assert n.flush_held(night) == 0
    assert n.flush_held(datetime(2026, 12, 9, 6, 0, tzinfo=UTC)) == 1  # 09:00 Nairobi
    assert "Bought gold" in got[-1].body


def test_broken_channel_does_not_stop_the_others() -> None:
    got: list[str] = []

    def broken(_: Notification) -> bool:
        raise OSError("no network")

    n = Notifier([broken, lambda x: got.append(x.title) is None])
    assert n.notify(Kind.CONNECTOR_DOWN, "MT5 disconnected", "reconnecting") and got == ["MT5 disconnected"]
    assert n.failures == 1


def test_remote_approvals_rules() -> None:
    r = RemoteApprovals()
    r.check("app")
    with pytest.raises(RemoteApprovalRefused, match="email"):
        r.check("email")
    with pytest.raises(RemoteApprovalRefused, match="not paired"):
        r.check("telegram", chat_id="42", pin="246810")
    with pytest.raises(ValueError):
        r.pair("42", "1234")
    r.pair("42", "246810")
    assert r.pin_hash is not None and "246810" not in r.pin_hash
    with pytest.raises(RemoteApprovalRefused, match="not paired"):
        r.check("telegram", chat_id="99", pin="246810")
    r.check("telegram", chat_id="42", pin="246810")
    for _ in range(3):
        with pytest.raises(RemoteApprovalRefused, match="Wrong PIN"):
            r.check("telegram", chat_id="42", pin="000000")
    with pytest.raises(RemoteApprovalRefused, match="locked"):
        r.check("telegram", chat_id="42", pin="246810")


def _bar(minutes: int, low: str, high: str, spread: str = "0") -> Bar:
    at = TUE + timedelta(minutes=minutes)
    return Bar(ts_open=at, ts_close=at + timedelta(minutes=15), open=Decimal(low), high=Decimal(high),
               low=Decimal(low), close=Decimal(high), spread=Decimal(spread))  # fmt: skip


def _idea(side: Side, stop: str, target: str, **kw: object) -> SignalRecord:
    base: dict[str, object] = {"id": "i1", "at": TUE, "symbol": "EURUSD", "side": side, "taken": False,
                               "entry": Decimal(100), "stop": Decimal(stop), "target": Decimal(target)}  # fmt: skip
    return SignalRecord.model_validate(base | kw)


def test_skipped_ideas_are_replayed_fairly() -> None:
    buy = _idea(Side.BUY, "98", "104")
    assert idea_outcome(buy, [_bar(0, "99", "103")]) is None
    assert idea_outcome(buy, [_bar(0, "99", "103"), _bar(15, "101", "104")]) == "target"
    assert idea_outcome(buy, [_bar(0, "97", "105")]) == "stop"  # both in one bar: the bad one counts
    assert idea_outcome(buy, [_bar(-15, "97", "105")]) is None  # that bar began before the idea
    sell = _idea(Side.SELL, "102", "96")
    assert idea_outcome(sell, [_bar(0, "96", "101")]) == "target"
    assert idea_outcome(sell, [_bar(0, "96", "101", "0.5")]) is None  # a sell closes at the ask
    assert idea_outcome(sell, [_bar(0, "97", "101.6", "0.5")]) == "stop"


async def test_replay_fills_in_only_decided_skipped_ideas() -> None:
    j = TradeJournal()
    for sid, kw in {"won": {}, "taken": {"taken": True}, "nostop": {"stop": None}, "gone": {"symbol": "NOPE"},
                    "fresh": {"at": TUE + timedelta(hours=9, minutes=30)}}.items():  # fmt: skip
        j.record_signal(_idea(Side.BUY, "98", "104", id=sid).model_copy(update=kw))

    async def bars(symbol: str, start: datetime, end: datetime) -> list[Bar]:
        if symbol == "NOPE":
            raise ValueError("not offered")
        return [_bar(600, "101", "105")] if end >= TUE + timedelta(hours=10) else []

    assert await replay_skipped(j, bars, TUE + timedelta(hours=10)) == 1
    assert {s.id: s.outcome_if_taken for s in j.signals()} == {
        "won": "target", "taken": None, "nostop": None, "gone": None, "fresh": None}  # fmt: skip
    assert await replay_skipped(j, bars, TUE + timedelta(hours=10)) == 0  # not checked twice
    j.record_signal(_idea(Side.BUY, "90", "120", id="flat"))
    assert await replay_skipped(j, bars, TUE + timedelta(days=11)) >= 1
    assert next(s for s in j.signals() if s.id == "flat").outcome_if_taken == "neither"
