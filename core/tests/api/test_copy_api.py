"""T18 endpoints on the demo core: import a file, read the card, forget the trader."""

from __future__ import annotations

import base64
from datetime import timedelta
from decimal import Decimal

from app.domain import Position, Side
from tests.copytrade import traders as t
from tests.copytrade.test_copier import FakeTrader
from tests.copytrade.test_copytrade import MT4

from .test_panel import TUESDAY, P


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def csv_of(h: t.TraderHistory) -> str:
    rows = ["Ticket,Open Date,Close Date,Symbol,Action,Lots,SL,Open Price,Close Price,Profit"]
    rows += [f"d,{f.time:%Y-%m-%d %H:%M},,,Deposit,,,,,{f.amount}" for f in h.flows]
    rows += [f"{x.id},{x.opened:%Y-%m-%d %H:%M},{x.closed:%Y-%m-%d %H:%M},{x.symbol},{'Buy' if x.side > 0 else 'Sell'},"
             f"{x.lots},{x.stop or ''},{x.open_price},{x.close_price},{x.profit}" for x in h.closed]  # fmt: skip
    return "\n".join(rows)


def test_import_read_and_forget(panel: P) -> None:
    assert panel.get("/v1/copy/traders") == []
    body = {"name": "Doubles up", "content": b64(csv_of(t.martingale(t.Market())))}
    assert len(body["content"]) > 64 * 1024  # above the normal request limit, allowed on this path only
    r = panel.post("/v1/copy/traders:import", body)
    assert r.status_code == 201, r.text
    card = r.json()
    assert card["verdict"] == "Avoid" and "size of trades after a win" in card["reasons"][0]
    (row,) = panel.get("/v1/copy/traders")
    assert row["id"] == card["id"] and row["verdict"] == "Avoid" and "chart" not in row
    assert panel.get(f"/v1/copy/traders/{card['id']}")["chart"]["dates"]
    for _ in range(2):
        gone = panel.c.delete(f"/v1/copy/traders/{card['id']}", headers=panel.h)
    assert gone.status_code == 404 and panel.get("/v1/copy/traders") == []


def test_problems_are_plain_and_nothing_is_traded(panel: P) -> None:
    for body, says in (
        ({"name": "x", "content": b64("Time,Price\n1,2\n")}, "columns were not recognised"),
        ({"name": "x", "content": "not base64!"}, "did not arrive complete"),
    ):
        r = panel.post("/v1/copy/traders:import", body)
        assert r.status_code == 422 and says in r.json()["error"]["message"]
    r = panel.post("/v1/copy/traders:from-account", {"name": "me"})
    assert r.status_code == 422 and "No MetaTrader 5 account is connected" in r.json()["error"]["message"]
    assert (
        panel.post("/v1/copy/traders:import", {"name": "s", "content": b64(MT4)}).json()["verdict"]
        == "Avoid"  # 1 lot of gold, no stop
    )
    assert panel.get("/v1/positions") == []
    big = panel.c.post("/v1/planner/run", headers=panel.h, content=b"x" * 70_000)
    assert big.status_code == 413


def test_follow_pause_and_stop_on_paper(panel: P) -> None:
    body = {"name": "Steady", "settings": {"allocation": "0.1", "mode": "fixed", "fixed_lots": "0.01"}}
    r = panel.post("/v1/copy/copies", body)
    assert r.status_code == 422 and "nobody to follow" in r.json()["error"]["message"]
    plans = panel.core.plans
    plans.copy_from = trader = FakeTrader()
    trader.history = t.grid(t.Market())
    r = panel.post("/v1/copy/copies", body | {"accept_unproven": True})
    assert r.status_code == 422 and "rated Avoid" in r.json()["error"]["message"]
    trader.history = t.steady(t.Market(months=6))
    r = panel.post("/v1/copy/copies", body)
    assert r.status_code == 422 and "not proven" in r.json()["error"]["message"]
    r = panel.post("/v1/copy/copies", body | {"accept_unproven": True})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert r.json()["money"] == "500.00" and "srv" not in r.text  # the account number is never shown

    name = next(s for s in panel.core.engine.paper.state.prices if s.startswith("EURUSD"))
    q = panel.core.engine.paper.state.prices[name]
    trader.specs[name] = trader.specs["EURUSD"]
    trader.open["7"] = Position(id="7", symbol=name, side=Side.BUY, lots=Decimal(1), open_price=q.ask,
                                open_time=TUESDAY - timedelta(seconds=2))  # fmt: skip
    copier = plans.copier()
    panel.c.portal.call(copier.poll, copier.copies[cid])  # type: ignore[union-attr]
    (row,) = panel.get("/v1/copy/copies")
    assert row["copied"] == 1, row["events"]
    assert panel.get("/v1/positions")[0]["lots"] == "0.01"
    assert panel.post(f"/v1/copy/copies/{cid}:pause").json()["status"] == "paused"
    assert panel.post(f"/v1/copy/copies/{cid}:pause").status_code == 409
    assert panel.post(f"/v1/copy/copies/{cid}:resume").json()["status"] == "active"
    r = panel.post(f"/v1/copy/copies/{cid}:stop", {"close": True})
    assert r.json()["status"] == "stopped" and r.json()["open"] == 0 and panel.get("/v1/positions") == []
    assert panel.c.delete(f"/v1/copy/copies/{cid}", headers=panel.h).status_code == 200
    assert panel.get("/v1/copy/copies") == []


def test_copy_limits_are_enforced_by_the_api(panel: P) -> None:
    for bad in ({"allocation": "0.5"}, {"multiplier": "5"}, {"max_drawdown": "0.9"}):
        assert panel.post("/v1/copy/copies", {"name": "x", "settings": bad}).status_code == 422
