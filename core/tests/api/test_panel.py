"""Companion-panel endpoints on the demo core (paper broker, made-up prices)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from starlette.testclient import TestClient

from app.api.auth import Auth
from app.api.devserver import build, touch_prices
from app.api.glue import pick
from app.api.server import create_app
from app.bridges.mt5_panel import Test
from app.bridges.overlay import OverlayWriter
from app.domain import AutonomyLevel, Quote, Timeframe, canonical_symbol
from app.execution import OVERRIDE_PHRASE


class P:
    def __init__(self, client: TestClient, core: Any, token: str) -> None:
        self.c, self.core, self.h = client, core, {"Authorization": f"Bearer {token}"}

    def get(self, path: str) -> Any:
        r = self.c.get(path, headers=self.h)
        assert r.status_code == 200, r.text
        return r.json()

    def post(self, path: str, body: Any = None) -> Any:
        touch_prices(self.core.engine.paper, TUESDAY)  # demo prices: no tick loop in tests
        return self.c.post(path, headers=self.h, json=body if body is not None else {})


@pytest.fixture
def panel(tmp_path: Path) -> Iterator[P]:
    core, _ = build(tmp_path, at=TUESDAY)  # markets open, whatever day the tests run
    assert core.plans is not None
    core.plans.overlay = OverlayWriter("12345", folder=tmp_path / "companion")
    asyncio.run(core.engine.paper.connect())
    auth = Auth()
    token = auth.issue_app_token()
    with TestClient(create_app(core, auth, hosts={"testserver"}), raise_server_exceptions=False) as c:
        yield P(c, core, token)


TUESDAY = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
GOLD = {
    "symbol": "XAUUSD",
    "capital": "5000",
    "target_profit": "40",
    "time_limit": "PT8H",
    "direction": "buy",
}


def test_plan_on_live_data_writes_the_overlay_and_paper_trades(panel: P) -> None:
    r = panel.post("/v1/planner/run", GOLD)
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["symbol"] == "XAUUSD.m"  # broker suffix found automatically
    assert plan["venue"] == "paper" and "lose about" in plan["confirmation"]
    assert plan["verdict"] in {"go", "caution", "warn", "blocked"}
    f = panel.core.plans.overlay.path("XAUUSD.m")
    body = json.loads(f.read_text(encoding="utf-8"))
    assert body["symbol"] == "XAUUSD.m"
    assert plan["chart"] and all(isinstance(x, str) and x for x in plan["chart"])  # T10: what the chart shows
    assert plan["market"].endswith(".") and "chart" in plan["market"]  # T11: multi-timeframe sentence
    st = plan["strategies"]  # T12: what the strategy library says
    assert st["verdict"] in {"trade", "no_trade", "none"} and st["reason"] and st["p_win"] is None
    assert all(x["rationale"] and x["status"] == "paper" for x in st["signals"])
    assert body["zones"] and all(z["from"] <= z["to"] and z["kind"] for z in body["zones"])  # boxes for MT5
    if plan["verdict"] == "blocked":
        pytest.skip("demo prices produced a blocked plan")
    s = panel.post(f"/v1/planner/{plan['id']}:send", {"paper": True}).json()
    assert s["state"] == "filled" and s["paper"]
    (pos,) = panel.get("/v1/positions")
    assert pos["managed"] and pos["venue"] == "paper" and pos["stop_loss"] is not None
    assert Decimal(pos["pnl"]) <= 0  # just opened: spread and costs only
    summ = panel.get("/v1/summary")
    assert summ["open_positions"] == 1 and summ["mode"] == "paper"


def test_real_trade_needs_confirmation_and_blocked_plans_cannot_be_sent(panel: P) -> None:
    small = panel.post("/v1/planner/run", GOLD | {"capital": "100"}).json()
    assert small["verdict"] == "blocked"
    r = panel.post(f"/v1/planner/{small['id']}:send", {"paper": True})
    assert r.status_code == 409 and "risk rule" in r.json()["error"]["message"]
    plan = panel.post("/v1/planner/run", GOLD).json()
    r = panel.post(f"/v1/planner/{plan['id']}:send", {"paper": False, "confirmed": False})
    assert r.status_code == 409 and "confirmation" in r.json()["error"]["message"]
    assert panel.post("/v1/planner/nope:send", {"paper": True}).status_code == 409


def test_paper_trade_is_allowed_in_any_mode(panel: P) -> None:
    panel.core.engine.permissions.set_account_mode(AutonomyLevel.SUGGEST, panel.core.clock())
    plan = panel.post("/v1/planner/run", GOLD).json()
    if plan["verdict"] == "blocked":
        pytest.skip("demo prices produced a blocked plan")
    assert panel.post(f"/v1/planner/{plan['id']}:send", {"paper": True}).json()["paper"] is True


def test_breakeven_and_close_from_the_panel(panel: P) -> None:
    panel.core.engine.permissions.set_account_mode(
        AutonomyLevel.AUTO, panel.core.clock(), typed_phrase=OVERRIDE_PHRASE
    )
    plan = panel.post("/v1/planner/run", GOLD).json()
    if plan["verdict"] == "blocked":
        pytest.skip("demo prices produced a blocked plan")
    panel.post(f"/v1/planner/{plan['id']}:send", {"paper": True})
    (pos,) = panel.get("/v1/positions")
    be = panel.post(f"/v1/positions/{pos['id']}:breakeven?venue=paper")
    assert (
        be.status_code == 409
    )  # price hasn't moved in favour: breakeven would widen the stop... or be refused
    closed = panel.post(f"/v1/positions/{pos['id']}:close?venue=paper")
    assert closed.status_code == 200 and panel.get("/v1/positions") == []
    assert panel.post("/v1/positions/nope:close?venue=paper").status_code == 404


def test_watchlist_rows(panel: P) -> None:
    rows = panel.get("/v1/watchlist")
    assert [r["symbol"] for r in rows] == ["XAUUSD.m", "EURUSD.m", "GBPUSD.m", "US30.m", "BTCUSD.m"]
    assert all(r["trend"] in {"up", "down", "none"} for r in rows)
    assert all(
        r["market"] and isinstance(r["tradeable"], bool) for r in rows
    )  # T11: summary for every market


def test_unknown_market_is_explained(panel: P) -> None:
    r = panel.post("/v1/planner/run", GOLD | {"symbol": "DOGEJPY"})
    assert r.status_code == 409 and "not available" in r.json()["error"]["message"]


def test_desktop_handshake_free_port_and_token_on_stdout(tmp_path: Path) -> None:
    """The Tauri window starts the core with --port 0 and reads port + token from the first stdout line."""
    import subprocess
    import sys

    import httpx

    proc = subprocess.Popen(
        [sys.executable, "-m", "app.api.devserver", "--port", "0", "--data", str(tmp_path)],
        cwd=Path(__file__).resolve().parents[2],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        assert proc.stdout is not None
        ready = json.loads(proc.stdout.readline())
        assert ready["event"] == "ready" and ready["port"] > 0 and len(ready["token"]) >= 32
        base = f"http://127.0.0.1:{ready['port']}"
        auth = {"Authorization": f"Bearer {ready['token']}"}
        for _ in range(50):  # uvicorn binds just after the ready line
            try:
                r = httpx.get(f"{base}/v1/health", headers={**auth, "Origin": "http://tauri.localhost"})
                break
            except httpx.ConnectError:
                import time

                time.sleep(0.1)
        assert r.status_code == 200
        assert r.headers.get("access-control-allow-origin") == "http://tauri.localhost"
        assert httpx.get(f"{base}/v1/summary").status_code == 401  # the token is required
    finally:
        proc.kill()
        proc.wait(5)


def test_strategy_library_and_analysis(panel: P) -> None:
    lib = panel.get("/v1/strategies")
    assert len(lib) == 20 and all(x["card"].startswith("# ") for x in lib)
    assert {x["status"] for x in lib} == {"paper", "control"}  # nothing approved without the validation lab
    assert len(panel.get("/v1/strategies/templates")) == 3
    ok = panel.post(
        "/v1/strategies/plans:check", {"name": "dip", "entry": [{"if": "rsi_below", "n": 2, "level": 10}]}
    )
    assert ok.status_code == 200 and ok.json() == {"ok": True, "id": "user:dip", "status": "paper"}
    bad = panel.post("/v1/strategies/plans:check", {"name": "x", "entry": [{"if": "moon_phase"}]})
    assert bad.status_code == 422 and "moon_phase" in bad.text
    a = panel.get("/v1/analysis/XAUUSD?timeframe=H1")
    assert a["symbol"] == "XAUUSD.m" and a["chart"] and a["market"] and a["strategies"]["verdict"]
    rng = a["strategies"]["range"]  # T27: the expected range, never a direction
    assert rng["level"] == 0.8 and rng["low"] < rng["last_close"] < rng["high"] and "80% range" in rng["text"]
    for s in a["strategies"]["signals"]:
        p = s["p_win"]
        assert p is None or (p["low"] <= p["point"] <= p["high"] and p["method"] in ("metalabel", "baserate")
                             and "break even" in p["text"])  # fmt: skip


def test_probability_models_from_the_panel(panel: P) -> None:
    r = panel.post("/v1/models/train", {"strategy": "s1_turtle", "symbols": ["XAUUSD", "EURUSD"],
                                        "timeframes": ["D1"], "years": 4})  # fmt: skip
    assert r.status_code == 200, r.text
    m = r.json()
    assert (
        m["strategy"] == "s1_turtle" and not m["active"] and "plain win rate" in m["reason"]
    )  # too few ideas
    assert panel.get("/v1/models")[0]["strategy"] == "s1_turtle"


def test_backtest_from_the_panel(panel: P) -> None:
    r = panel.post(
        "/v1/backtests", {"strategy": "s1_turtle", "symbols": ["XAUUSD"], "timeframe": "D1", "years": 2}
    )
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["symbols"] == ["XAUUSD.m"] and b["verdict"]["text"] and b["metrics"]["trades"] is not None
    assert b["benchmarks"]["buy_and_hold"] and Path(b["report"]).exists()
    assert panel.get("/v1/backtests")[0]["id"] == b["id"]
    bad = panel.post("/v1/backtests", {"strategy": "s7_carry", "symbols": ["XAUUSD"]})
    assert bad.status_code == 422 and "can be backtested" in bad.text


def test_validation_from_the_panel(panel: P) -> None:
    """T14: the report card comes back, the approval is recorded, and nothing becomes live-approved without paper."""
    r = panel.post(
        "/v1/validations", {"strategy": "s1_turtle", "symbols": ["XAUUSD"], "timeframe": "D1", "years": 6}
    )
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["status"] in ("experimental", "paper") and v["verdict"]["text"]
    assert len(v["items"]) >= 13 and all(i["level"] in ("green", "amber", "red") for i in v["items"])
    assert Path(v["report"]).exists() and v["numbers"]["trials"] >= 1
    rec = panel.get("/v1/validations")[0]
    assert rec["strategy"] == "s1_turtle" and rec["status"] == v["status"] and "oos_r" not in rec["metrics"]
    bad = panel.post("/v1/validations", {"strategy": "s7_carry", "symbols": ["XAUUSD"]})
    assert bad.status_code == 422
    # T15: the goal planner runs on the out-of-sample trades this validation recorded
    body = {
        "capital": "1000",
        "target": 0.2,
        "horizon_days": 180,
        "max_loss": 0.1,
        "strategies": ["s1_turtle"],
    }
    if v["numbers"]["trades"] == 0:  # the demo history is short: no walk-forward trades to simulate
        g = panel.post("/v1/goals", body)
        assert g.status_code == 422 and "no out-of-sample trades" in g.text
        a = panel.core.plans.lab().approvals("s1_turtle")[0]
        rng = np.random.default_rng(0)
        oos_r = np.where(rng.random(300) < 0.4, 2.2, -1.0).tolist()
        a.metrics |= {"oos_r": oos_r, "oos": a.metrics["oos"] | {"trades": 300, "years": 3.0}}
        panel.core.plans.lab().save_approval(a)
    g = panel.post("/v1/goals", body)
    assert g.status_code == 200, g.text
    out = g.json()
    assert out["source"]["strategies"] == ["s1_turtle"] and out["source"]["statuses"] == [v["status"]]
    assert out["disclaimer"].startswith("Simulations are estimates") and all(
        n["text"] for n in out["numbers"]
    )
    assert any("Not approved by the validation lab" in w for w in out["warnings"])
    assert out["currency"] == "USD" and out["goal"]["current_risk"] is not None
    assert panel.post("/v1/goals", body).json() == out  # cached
    none = panel.post("/v1/goals", body | {"strategies": ["s3_ma_pullback"]})
    assert none.status_code == 422 and "validation lab" in none.text
    assert panel.post("/v1/goals", body | {"max_loss": 1.5}).status_code == 422


def test_learn_mode_from_the_panel(panel: P) -> None:
    """T30: glossary, lessons path with quiz, challenges, coach report and debriefs."""
    g = panel.get("/v1/learn/glossary")
    assert g["stop_loss"]["short"].endswith(".") and g["stop_loss"]["lesson"] == "stops-and-targets"
    path = panel.get("/v1/learn/lessons")
    assert len(path) == 11 and path[0]["unlocked"] and not path[1]["unlocked"]
    one = panel.get(f"/v1/learn/lessons/{path[0]['id']}")
    assert one["body"] and all("answer" not in q for q in one["quiz"])
    locked = panel.c.get(f"/v1/learn/lessons/{path[2]['id']}", headers=panel.h)
    assert locked.status_code == 409
    assert panel.c.get("/v1/learn/lessons/nope", headers=panel.h).status_code == 404
    from app.coach import lesson

    ls = lesson(path[0]["id"])
    assert ls is not None
    r = panel.post(f"/v1/learn/lessons/{ls.id}/quiz", {"answers": [q.answer for q in ls.quiz]})
    assert r.status_code == 200 and r.json()["passed"] and r.json()["results"][0]["why"]
    assert panel.get("/v1/learn/lessons")[1]["unlocked"]
    ch = panel.post("/v1/learn/challenges/careful-ten:start").json()
    assert next(c for c in ch if c["id"] == "careful-ten")["started"]
    assert panel.post("/v1/learn/challenges/nope:start").status_code == 404
    coach = panel.get("/v1/learn/coach")
    assert coach["focus"].startswith("Next week") and "text" in coach
    assert isinstance(panel.get("/v1/journal/debriefs"), list)


def idea(
    sid: str, side: str = "buy", stop: float | None = 90.0, target: float = 120.0, **kw: Any
) -> dict[str, Any]:
    return {"id": sid, "name": sid.upper(), "side": side, "stop": stop, "targets": [target], "order_type": "market",
            "confidence": 0.5, "skipped": None, "rationale": ["because"]} | kw  # fmt: skip


def test_pick_takes_the_best_tested_setup_that_can_still_be_entered() -> None:
    q = Quote(symbol="USA500", bid=Decimal(100), ask=Decimal(101), ts=TUESDAY)

    sym = canonical_symbol("USA500")

    def choose(*signals: dict[str, Any], verdict: str = "trade") -> tuple[str | None, str]:
        tests = [Test("good", sym, "M15", 200, 0.5, 0.1), Test("bad", sym, "M15", 200, 0.3, -0.2),
                 Test("other_tf", sym, "D1", 200, 0.5, 0.9)]  # fmt: skip
        view = {"verdict": verdict, "side": "buy", "reason": "Strategies disagree.", "signals": list(signals)}
        best, why = pick(view, q, tests, "USA500", Timeframe.M15)
        return (best["id"] if best else None), why

    assert choose(idea("bad", confidence=0.9), idea("other_tf", confidence=0.8), idea("good"))[0] == "good"
    assert choose(idea("bad", confidence=0.9), idea("untested"))[0] == "untested"
    for late in (
        {"stop": 101.5},
        {"target": 100.5},
        {"stop": None},
        {"order_type": "stop"},
        {"side": "sell"},
    ):
        assert choose(idea("good", **late))[0] is None  # type: ignore[arg-type]
    got, why = choose(idea("good", skipped="Skipped: US CPI in 20 min"))
    assert got is None and "GOOD says buy" in why and "US CPI" in why
    assert "15-minute" in choose()[1]
    assert choose(idea("good"), verdict="no_trade") == (None, "No good trade now: Strategies disagree")


@pytest.mark.parametrize("has_setup", [True, False])
def test_automatic_direction_names_the_strategy_or_says_no_trade(
    panel: P, monkeypatch: pytest.MonkeyPatch, has_setup: bool
) -> None:
    plans = panel.core.plans
    assert plans is not None
    entry = float(panel.post("/v1/planner/run", GOLD).json()["entry"])
    signals = (
        [idea("s1_turtle", "sell", entry + 8, entry - 20, status="paper", p_win=None)] if has_setup else []
    )
    view = {"verdict": "trade" if has_setup else "none", "side": "sell" if has_setup else None, "reason": "r"}
    monkeypatch.setattr(plans, "strategy_view", lambda *_: view | {"signals": signals, "range": None})
    monkeypatch.setattr(plans, "news_block", lambda *_: None)
    plan = panel.post("/v1/planner/run", GOLD | {"direction": "auto"}).json()
    if has_setup:
        assert plan["side"] == "sell" and "S1_TURTLE says sell" in plan["direction_reason"]
        assert float(plan["stop"]) == pytest.approx(entry + 8, abs=0.02)
        assert float(plan["target"]) == pytest.approx(entry - 20, abs=0.02)
        picked = plan["strategies"]["picked"]
        assert picked["why"] == ["because"] and not picked["proven"] and "Not proven" in picked["test"]
        assert plan["verdict"] != "go"
    else:
        assert plan["side"] is None and plan["reasons"][0].startswith("No good trade now")
        assert "picked" not in plan["strategies"]
        assert panel.post(f"/v1/planner/{plan['id']}:send", {"paper": True}).status_code == 409


async def test_the_mt5_buttons_plan_and_place_through_the_real_planner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from app.bridges import mt5_panel

    monkeypatch.setattr(mt5_panel, "QUIET", (0, 900))  # the test clock stands on a quarter hour
    core, _ = build(tmp_path, at=TUESDAY)
    await core.engine.paper.connect()
    touch_prices(core.engine.paper, TUESDAY)
    pilot = SimpleNamespace(view=lambda: {"running": [], "demo": {"mode": "paper"}})
    chart = mt5_panel.ChartPanel(core.plans, pilot, "7", folder=tmp_path / "companion")  # type: ignore[arg-type]
    chart.folder.mkdir(exist_ok=True)
    (chart.folder / "ask_7_XAUUSD.m_M15.txt").write_text("XAUUSD.m|M15")

    async def press(what: str) -> str:
        (chart.folder / "do_7_XAUUSD.m_M15.txt").write_text(what)
        assert await chart.act()
        await chart.step()
        return (chart.folder / "panel_7_XAUUSD.m_M15.txt").read_text(encoding="utf-8")

    said = await press("auto||5000.00|40.00")
    assert "TRADE PLAN (M15 candles" in said and ("NO TRADE" in said or "STRATEGY:" in said)
    said = await press("buy||5000.00|40.00")
    assert "h|TRADE PLAN" in said and "Verdict: " in said and "practice trades" in said
    plan_id = said.rsplit("p|", 1)[1].strip()
    if plan_id == "-":
        pytest.skip("demo prices produced a blocked plan")
    assert "Trade opened (practice): BUY" in await press(f"place|{plan_id}|5000.00|40.00")
    assert len(await core.engine.paper.positions()) == 1
