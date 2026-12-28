"""T26 endpoints: who may use them, and what they refuse."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from app.api import golive_routes
from app.api.glue import PlanService
from app.api.setup import SetupStore
from app.domain import AutonomyLevel
from app.planner.planner import Planner
from tests.api.test_api import ORDER, Ctx, make


@pytest.fixture
def api(tmp_path: Path) -> Iterator[Ctx]:
    c = make(tmp_path, AutonomyLevel.APPROVE)
    e = c.core.engine
    c.core.plans = PlanService(engine=e, planner=Planner(e.risk), clock=c.core.clock)
    c.core.source = {"kind": "mt5", "account": "HFM-Demo:1"}
    e.live.is_demo = True  # type: ignore[union-attr]
    golive_routes.attach(c.core, tmp_path)
    with c.client:
        yield c


def items(body: dict[str, object]) -> dict[str, bool]:
    return {i["id"]: i["done"] for i in body["items"]}  # type: ignore[index, attr-defined]


def test_the_list_is_readable_but_the_browser_extension_changes_nothing(api: Ctx) -> None:
    ext = api.pair()
    assert api.get("/v1/golive", token=ext).status_code == 200
    job = {"strategy": "s1_turtle", "symbol": "EURUSD", "timeframe": "D1"}
    refused = [
        api.post("/v1/golive/limits", {}, token=ext),
        api.post("/v1/golive/test-broker", {"symbol": "EURUSD"}, token=ext),
        api.get("/v1/alerts", token=ext),
        api.post("/v1/alerts/test", {}, token=ext),
        api.post("/v1/autopilot", job, token=ext),
        api.post("/v1/autopilot:demo", {"on": True}, token=ext),
        api.post("/v1/trading:resume", {}, token=ext),
    ]
    assert [r.status_code for r in refused] == [403] * 7


def test_limits_broker_test_and_kill_switch_tick_their_items(api: Ctx) -> None:
    assert not any(items(api.get("/v1/golive").json()).values())
    assert items(api.post("/v1/golive/limits", {}).json())["limits"]
    s = api.get("/v1/settings").json()["settings"] | {"risk_per_trade": "0.001"}
    api.put("/v1/settings", {"settings": s})
    assert not items(api.get("/v1/golive").json())["limits"], "changed limits have to be read again"
    r = api.post("/v1/golive/test-broker", {"symbol": "EURUSD"})
    assert r.status_code == 200, r.text
    assert len(r.json()["steps"]) == 8 and items(r.json())["demo_test"]
    api.core.engine.live.is_demo = False  # type: ignore[union-attr]
    assert (
        "demo account" in api.post("/v1/golive/test-broker", {"symbol": "EURUSD"}).json()["error"]["message"]
    )
    api.core.engine.live.is_demo = True  # type: ignore[union-attr]

    coid = api.post("/v1/orders", ORDER).json()["client_order_id"]
    assert api.post(f"/v1/approvals/{coid}:approve").json()["state"] == "filled"
    api.post("/v1/killswitch", {"close_positions": True})
    assert items(api.get("/v1/golive").json())["kill_switch"]


def test_the_demo_switch_needs_a_demo_account(api: Ctx, tmp_path: Path) -> None:
    api.core.setup = SetupStore(tmp_path / "setup.db")
    e = api.core.engine
    assert not e.demo_strategies()
    e.live.is_demo = False  # type: ignore[union-attr]
    r = api.post("/v1/autopilot:demo", {"on": True})
    assert r.status_code == 409 and "demo account" in r.json()["error"]["message"] and not e.demo_strategies()
    e.live.is_demo = True  # type: ignore[union-attr]
    assert api.post("/v1/autopilot:demo", {"on": True}).json()["demo"]["on"] and e.demo_strategies()
    assert SetupStore(tmp_path / "setup.db").state.demo_strategies, "kept after a restart"
    assert not api.post("/v1/autopilot:demo", {"on": False}).json()["demo"]["on"] and not e.demo_strategies()


def test_trading_can_be_switched_on_again_after_the_kill_switch(api: Ctx) -> None:
    api.post("/v1/killswitch", {"close_positions": True})
    assert api.get("/v1/health").json()["kill_switch"]
    assert api.post("/v1/trading:resume", {}).json()["kill_switch"] is False
    assert not api.get("/v1/health").json()["kill_switch"]
    ledger = api.core.engine.risk.ledger
    ledger.halt("the account is 12% below its peak")
    r = api.post("/v1/trading:resume", {})
    assert r.status_code == 409 and "12%" in r.json()["error"]["message"] and ledger.state.halted
    perms = api.core.engine.permissions
    perms.pause_auto("check")
    assert api.post("/v1/trading:resume", {"reviewed": True}).status_code == 200 and not ledger.state.halted
    assert not perms.state.auto_paused
    assert ledger.state.peak_equity > Decimal(0)


def test_autopilot_jobs_over_the_api(api: Ctx) -> None:
    job = {"strategy": "s1_turtle", "symbol": "EURUSD", "timeframe": "D1"}
    r = api.post("/v1/autopilot", job)
    assert r.status_code == 201, r.text
    assert [j["key"] for j in r.json()["running"]] == ["s1_turtle|EURUSD|D1"] and r.json()["choices"]
    assert api.post("/v1/autopilot", job | {"symbol": "NOPE"}).status_code == 409
    assert api.post("/v1/autopilot:remove", job).json()["running"] == []
    assert api.post("/v1/autopilot:remove", job).status_code == 404


def test_phone_alerts_need_a_channel(api: Ctx) -> None:
    assert api.get("/v1/alerts").json()["channels"] == []
    assert api.post("/v1/alerts/test", {}).status_code == 409
    assert (
        api.put(
            "/v1/alerts", {"quiet_start": "22:00", "quiet_end": "07:00", "tz": "Africa/Nairobi"}
        ).status_code
        == 200
    )
    assert api.put("/v1/alerts", {"quiet_start": "late", "tz": "UTC"}).status_code == 422
