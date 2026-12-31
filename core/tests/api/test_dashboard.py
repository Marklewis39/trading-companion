"""T22: the full dashboard's endpoints on the demo core (paper broker, made-up prices)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.api.dashboard import pip_size, rank, surprise_text, ticket
from app.bridges.mt5_panel import Test as SavedTest
from app.domain import AssetClass, Side, SymbolSpec
from app.news.events import EconomicEvent, Impact

from ..coach.test_coach import trade
from .test_panel import GOLD, TUESDAY, P


def test_home_cards(panel: P) -> None:
    h = panel.get("/v1/home")
    (a,) = h["accounts"]
    assert a["venue"] == "paper" and Decimal(a["equity"]) > 0 and a["today_pnl"] == "0.00"
    assert a["loss_used"] == 0 and Decimal(a["loss_limit"]) == Decimal(a["equity"]) * Decimal("0.03")
    assert h["mode"] == "paper" and h["kill_switch"] is False and h["risk_per_trade"] == 0.005


def test_recovery_sizing_is_suggested_and_the_user_decides(panel: P) -> None:
    assert panel.get("/v1/home")["accounts"][0]["recovery"] is None
    assert panel.post("/v1/planner/run", GOLD).json()["recovery"] is None
    journal = panel.core.journal
    for i in range(2):
        journal.record_trade(trade(i, -10, tags={"venue": "live"}))
    assert panel.get("/v1/home")["accounts"][0]["recovery"] is None  # another account's losses
    for i in range(2, 4):
        journal.record_trade(trade(i, -10, tags={"venue": "paper"}))
    assert panel.get("/v1/home")["accounts"][0]["recovery"]["to_recover"] == "20.00"
    full = panel.post("/v1/planner/run", GOLD).json()
    assert full["recovery"]["max_risk"] == "12.50"  # half of 0.5% of 5000
    assert Decimal(full["risk_money"]) > Decimal("12.50")  # only a suggestion: the plan itself is unchanged
    half = panel.post("/v1/planner/run", GOLD | {"max_risk": "12.50"}).json()
    assert half["recovery"] is None and Decimal(half["risk_money"]) <= Decimal("12.50")


def test_chart_with_overlays_markers_and_a_plain_read(panel: P) -> None:
    c = panel.get("/v1/chart/XAUUSD?timeframe=H1&count=200")
    assert c["symbol"] == "XAUUSD.m" and 200 <= len(c["bars"]) <= 201
    ts = [b["time"] for b in c["bars"]]
    assert ts == sorted(ts) and len(set(ts)) == len(ts)
    assert all(
        b["low"] <= min(b["open"], b["close"]) and b["high"] >= max(b["open"], b["close"]) for b in c["bars"]
    )
    assert c["ema50"] and c["ema200"] and c["ema50"][-1]["time"] <= ts[-1]
    o = c["overlays"]
    assert o["boxes"] and all(b["from"] <= b["to"] and b["start"] >= ts[0] for b in o["boxes"])
    assert all(x["time"] >= ts[0] for x in o["labels"])
    assert c["explain"]["market"].endswith(".") and c["explain"]["chart"]
    assert panel.c.get("/v1/chart/NOPE", headers=panel.h).status_code in (404, 422)


def test_chart_of_a_past_moment_holds_nothing_from_later(panel: P) -> None:
    now = panel.get("/v1/chart/XAUUSD?timeframe=H1&count=200")
    cut = now["bars"][100]["time"]
    until = datetime.fromtimestamp(cut, UTC).isoformat().replace("+00:00", "Z")
    then = panel.get(f"/v1/chart/XAUUSD?timeframe=H1&count=200&until={until}")
    ts = [b["time"] for b in then["bars"]]
    assert len(ts) == 200 and ts[-1] == now["bars"][99]["time"]  # the last candle closed by then
    assert then["bars"][-1]["close"] == now["bars"][99]["close"]
    assert all(m["time"] <= cut for m in then["markers"])
    bad = panel.c.get("/v1/chart/XAUUSD?until=2026-01-01T00:00:00", headers=panel.h)
    assert bad.status_code == 422  # a time without a time zone is refused


def test_market_detail_says_why_it_is_moving(panel: P) -> None:
    m = panel.get("/v1/markets/EURUSD")
    assert m["symbol"].startswith("EURUSD") and m["layers"] and m["layers"][0]["timeframe"] == "D1"
    assert m["why"] and all(s.endswith(".") for s in m["why"])


def test_calendar_and_surprise_words(panel: P) -> None:
    assert isinstance(panel.get("/v1/calendar?hours=48"), list)
    ev = EconomicEvent(source="t", value_id="1", event_id="cpi", time_utc=TUESDAY, country="US", currency="USD",
                       title="CPI y/y", impact=Impact.HIGH, actual=3.4, forecast=3.1, unit="%", z_surprise=1.8)  # fmt: skip
    assert surprise_text(ev) == ("USD CPI y/y came in at 3.4% against 3.1% expected (higher than expected, "
                                 "a surprise usually read as good for the USD).")  # fmt: skip
    assert surprise_text(ev.model_copy(update={"actual": None})) is None
    assert "as expected" in (surprise_text(ev.model_copy(update={"actual": 3.1, "z_surprise": 0.0})) or "")


EURUSD = SymbolSpec(symbol="EURUSD", base="EUR", quote="USD", asset_class=AssetClass.FX, digits=5,
                    tick_size=Decimal("0.00001"), tick_value=Decimal("1"), tick_value_ccy="USD",
                    contract_size=Decimal(100000), lot_min=Decimal("0.01"), lot_step=Decimal("0.01"),
                    lot_max=Decimal(100), margin_rate=Decimal("0.01"))  # fmt: skip


def test_trade_ticket_breakdown_in_the_spec_order() -> None:
    """$10 risk on a 20-pip stop: $0.50 per pip, 0.05 lots; 40 pips target = 2R."""
    assert pip_size(5) == pytest.approx(0.0001) and pip_size(2) == pytest.approx(0.01)
    t = ticket(EURUSD, Side.BUY, Decimal("1.10000"), Decimal("1.09800"),
               Decimal("1.10400"), Decimal(10), Decimal(2000), Decimal("0.00010"), "USD")  # fmt: skip
    assert (
        t["ok"] and t["lots"] == "0.05" and t["risk"] == "10.00" and t["per_pip"] == "0.50" and t["r"] == 2.0
    )
    assert t["stop_pips"] == "20.0" and t["margin"] == "55.00" and t["notional"] == "5500.00"
    assert 1 / 3 < t["breakeven"] < 0.4  # 1/3 without costs; the spread pushes it up
    lines = t["lines"]
    assert lines[0] == "Wrong if price reaches 1.09800."
    assert lines[1] == "Cost of this trade if wrong: 10.00 USD (0.50%) = 1R."
    assert lines[2] == "10.00 ÷ 20.0 pips = 0.50 USD/pip → 0.05 lots."
    assert lines[3].startswith("Capital used: margin 55.00 USD") and lines[3].endswith(
        "This is not your risk."
    )
    assert lines[4].startswith("Target 2.0R → needs to win 3") and lines[4].endswith(
        "of the time after costs."
    )
    small = ticket(EURUSD, Side.BUY, Decimal("1.10000"),
                   Decimal("1.09000"), Decimal("1.12000"), Decimal("0.50"), Decimal(100), Decimal("0.0001"), "USD")  # fmt: skip
    assert not small["ok"] and "smallest size" in small["problem"]


def test_ideas_have_a_ticket_and_are_cached(panel: P) -> None:
    r = panel.get("/v1/ideas")
    assert r["markets"] == len(panel.core.plans.watchlist) and r["cached"] is False
    for i in r["ideas"]:
        assert i["symbol"] and i["side"] in ("buy", "sell") and i["ticket"]["stop"] is not None
        if i["ticket"]["ok"]:
            assert len(i["ticket"]["lines"]) == 5 and i["ticket"]["risk_pct"] <= 0.0051
    assert panel.get("/v1/ideas")["cached"] is True


def test_best_trade_now_ranks_and_says_what_speaks_against_each() -> None:
    def row(id_: str, costs: str, skipped: str | None = None) -> dict[str, object]:
        return {"id": id_, "symbol": "EURUSD.m", "timeframe": "H1", "skipped": skipped,
                "ticket": {"ok": True, "costs": costs, "risk": "10.00"}}  # fmt: skip

    tests = [SavedTest("good", "EURUSD", "H1", 100, 0.5, 0.1), SavedTest("bad", "EURUSD", "H1", 100, 0.4, -0.1),
             SavedTest("news", "EURUSD", "H1", 100, 0.5, 0.3)]  # fmt: skip
    small = row("good", "0") | {"ticket": {"ok": False, "problem": "too small"}}
    rows = [
        row("bad", "2.00"),
        row("untested", "0.50"),
        small,
        row("news", "0.50", "Skipped: CPI"),
        row("good", "0.50"),
    ]
    r = rank(rows, tests)
    assert r[0]["id"] == "good" and r[0]["against"] == [] and r[0]["cost_share"] == 0.05
    assert "100 trades" in r[0]["test"]
    assert r[1]["id"] == "news" and r[1]["against"] == ["Skipped: CPI"]
    assert {len(x["against"]) for x in r[1:4]} == {1}
    assert r[-1]["id"] == "bad" and len(r[-1]["against"]) == 2 and "20%" in r[-1]["against"][0]
    assert rank([], tests) == []


def test_best_trade_now_is_advice_only(panel: P) -> None:
    before = len(panel.get("/v1/orders")), len(panel.get("/v1/positions"))
    r = panel.c.get("/v1/ideas/best", headers=panel.h)  # the test clock stands at a quarter hour
    assert r.status_code == 409 and "Try again at" in r.json()["error"]["message"]
    now = panel.core.plans.clock() + timedelta(minutes=1)
    panel.core.plans.clock = lambda: now
    r = panel.get("/v1/ideas/best")
    assert (r["idea"] is None) == (r["setups"] == 0)
    assert r["good"] is (r["idea"] is not None and r["idea"]["against"] == [])
    assert (len(panel.get("/v1/orders")), len(panel.get("/v1/positions"))) == before


def test_tighten_stop_partial_close_and_notes(panel: P) -> None:
    plan = panel.post("/v1/planner/run", GOLD).json()
    if plan["verdict"] == "blocked":
        pytest.skip("demo prices produced a blocked plan")
    panel.post(f"/v1/planner/{plan['id']}:send", {"paper": True})
    (pos,) = panel.get("/v1/positions")
    entry, stop = Decimal(pos["open_price"]), Decimal(pos["stop_loss"])
    sign = 1 if pos["side"] == "buy" else -1
    wider = stop - sign * Decimal(5)
    r = panel.post(f"/v1/positions/{pos['id']}:stop?venue=paper", {"stop": str(wider)})
    assert r.status_code == 409 and "closer" in r.json()["error"]["message"]
    tighter = stop + (entry - stop) / 2  # halfway towards the entry
    r = panel.post(f"/v1/positions/{pos['id']}:stop?venue=paper", {"stop": str(tighter)})
    assert r.status_code == 200, r.text
    assert Decimal(panel.get("/v1/positions")[0]["stop_loss"]) == tighter
    lots = Decimal(pos["lots"])
    if lots >= Decimal("0.02"):
        half = (lots / 2).quantize(Decimal("0.01"))
        r = panel.post(f"/v1/positions/{pos['id']}:close?venue=paper&lots={half}")
        assert r.status_code == 200 and r.json()["closed"] is False
        assert Decimal(panel.get("/v1/positions")[0]["lots"]) == lots - half
    r = panel.post(f"/v1/positions/{pos['id']}:close?venue=paper")
    assert r.status_code == 200 and r.json()["closed"] is True
    panel.core.clock = lambda: TUESDAY + timedelta(minutes=5)
    assert panel.c.portal is not None
    panel.c.portal.call(panel.core.engine.reconcile, True)  # the engine loop journals the closed trade
    trades = panel.get("/v1/journal?days=30")["trades"]
    assert trades
    pid = trades[-1]["position_id"]
    r = panel.c.put(
        f"/v1/journal/notes/{pid}", headers=panel.h, json={"text": "  Entered late, chased the move. "}
    )
    assert r.status_code == 200
    assert panel.get("/v1/journal?days=30")["trades"][-1]["note"] == "Entered late, chased the move."
    panel.c.put(f"/v1/journal/notes/{pid}", headers=panel.h, json={"text": ""})
    assert panel.get("/v1/journal?days=30")["trades"][-1]["note"] is None


def test_simulate_an_idea_with_its_own_stop_and_target(panel: P) -> None:
    first = panel.post("/v1/planner/run", GOLD | {"direction": "buy"}).json()
    entry, stop = Decimal(first["entry"]), Decimal(first["stop"])
    mine_stop, mine_target = entry - (entry - stop) * Decimal("0.8"), entry + (entry - stop) * 2
    r = panel.post(
        "/v1/planner/run", GOLD | {"direction": "buy", "stop": str(mine_stop), "target": str(mine_target)}
    )
    plan = r.json()
    assert Decimal(plan["stop"]) == mine_stop.quantize(Decimal(plan["stop"])) and Decimal(
        plan["target"]
    ) == mine_target.quantize(Decimal(plan["target"]))
    wrong = panel.post("/v1/planner/run", GOLD | {"direction": "buy", "stop": str(entry + 5)}).json()
    assert wrong["verdict"] == "blocked" and any("wrong side" in x for x in wrong["reasons"])
