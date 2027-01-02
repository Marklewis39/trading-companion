"""First-run setup (T23): onboarding answers, safe-defaults reset, the go-live phrase, the small-account check and
the practice account priced by a live connector."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from app.api.auth import Auth
from app.api.devserver import build, demo_symbols, touch_prices
from app.api.server import create_app
from app.api.setup import BEGINNER_EARLY_PHRASE, GO_LIVE_PHRASE, SetupStore, watchlist
from app.connectors.paper import LivePaperBroker, PaperBroker, PaperConfig
from app.domain import AccountState, Bar, OrderIntent, OrderType, Side
from app.journal import AuditType

TUESDAY = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


class C:
    def __init__(self, client: TestClient, core: Any, token: str) -> None:
        self.c, self.core, self.h = client, core, {"Authorization": f"Bearer {token}"}

    def get(self, path: str) -> Any:
        r = self.c.get(path, headers=self.h)
        assert r.status_code == 200, r.text
        return r.json()

    def send(self, method: str, path: str, body: Any = None) -> Any:
        touch_prices(self.core.engine.paper, TUESDAY)
        return self.c.request(method, path, headers=self.h, json=body if body is not None else {})


@pytest.fixture
def app(tmp_path: Path) -> Iterator[C]:
    core, _ = build(tmp_path, at=TUESDAY)
    core.setup = SetupStore(tmp_path / "state.db")
    asyncio.run(core.engine.paper.connect())
    auth = Auth()
    token = auth.issue_app_token()
    with TestClient(create_app(core, auth, hosts={"testserver"}), raise_server_exceptions=False) as c:
        yield C(c, core, token)


def audit_actions(core: Any) -> list[str]:
    return [e["name"] for e in core.audit.events()]


def test_onboarding_answers_are_saved_audited_and_set_beginner_risk(app: C) -> None:
    s = app.get("/v1/setup")
    assert s["onboarding"]["done"] is False and s["go_live_phrase"] == GO_LIVE_PHRASE
    assert isinstance(s["terminals"], list) and s["source"]["kind"] == "demo"
    r = app.send(
        "PUT",
        "/v1/setup",
        {"experience": "new", "markets": ["gold", "crypto"], "risk_statement_accepted": True},
    )
    assert r.status_code == 200, r.text
    assert r.json()["restart_needed"] is False
    assert app.core.engine.risk.ledger.state.settings.risk_per_trade == Decimal("0.0025")  # stricter: at once
    r = app.send(
        "PUT", "/v1/setup", {"platform": "mt5", "mt5_terminal": "C:/MT5/terminal64.exe", "done": True}
    )
    assert r.json()["restart_needed"] is True
    st = SetupStore(
        app.core.setup.db.execute("pragma database_list").fetchone()[2]
    ).state  # reloads from disk
    assert st.done and st.completed_at is not None and st.markets == ["gold", "crypto"]
    assert "onboarding" in audit_actions(app.core)
    assert app.get("/v1/summary")["setup_done"] is True
    bad = app.send("PUT", "/v1/setup", {"platform": "telegram"})
    assert bad.status_code == 422


def test_reset_to_safe_defaults_restores_paper_mode_and_limits(app: C) -> None:
    pm = app.core.engine.permissions
    pm.set_account_mode(pm.state.account.__class__("approve"), TUESDAY)
    pm.set_strategy_mode("trend", pm.state.account)
    tight = app.core.engine.risk.ledger.state.settings.model_copy(update={"risk_per_trade": Decimal("0.001")})
    app.core.engine.risk.ledger.change_settings(tight, TUESDAY)
    r = app.send("POST", "/v1/setup/reset")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "paper" and pm.state.strategies == {}
    assert "risk_per_trade" in body["waiting_24h"]  # back to 0.5% is MORE risk than 0.1%: waits 24 h
    assert "reset_safe_defaults" in audit_actions(app.core)


class RealAccount:
    """Stands in for a real-money MT5 account (only what the permissions endpoint looks at)."""

    is_real = True
    connected = True

    async def account(self) -> AccountState:
        return AccountState(account_id="Broker-Live:777", currency="USD", balance=Decimal(1000),
                            equity=Decimal(1000), as_of=TUESDAY)  # fmt: skip


def test_real_money_needs_risk_capital_check_and_the_typed_phrase(app: C) -> None:
    app.core.engine.live = RealAccount()
    r = app.send("PUT", "/v1/permissions", {"level": "approve", "go_live_phrase": GO_LIVE_PHRASE})
    assert r.status_code == 409 and "rent, food" in r.json()["error"]["message"]
    app.send("PUT", "/v1/setup", {"risk_capital_ok": True})
    r = app.send("PUT", "/v1/permissions", {"level": "approve"})
    msg = r.json()["error"]["message"]
    assert r.status_code == 409 and GO_LIVE_PHRASE in msg and "Broker-Live:777" in msg and "0.50%" in msg
    r = app.send("PUT", "/v1/permissions", {"level": "approve", "go_live_phrase": "i accept"})
    assert r.status_code == 409
    r = app.send("PUT", "/v1/permissions", {"level": "approve", "go_live_phrase": GO_LIVE_PHRASE})
    assert r.status_code == 200 and r.json()["effective"] == "approve"
    last = app.core.audit.events(type_=AuditType.PERMISSION_CHANGED)[-1]
    assert last["real_money_confirmed"] is True
    assert app.send("PUT", "/v1/permissions", {"level": "paper"}).status_code == 200  # going down: no phrase


def test_real_money_waits_in_paper_after_a_raised_limit_takes_effect(app: C) -> None:
    app.core.engine.live = RealAccount()
    app.send("PUT", "/v1/setup", {"risk_capital_ok": True})
    yes = {"level": "approve", "go_live_phrase": GO_LIVE_PHRASE}
    assert app.send("PUT", "/v1/permissions", yes).json()["effective"] == "approve"
    ledger, pm = app.core.engine.risk.ledger, app.core.engine.permissions
    ledger.change_settings(
        ledger.settings.model_copy(update={"risk_per_trade": Decimal("0.01")}), TUESDAY - timedelta(hours=24)
    )
    assert (
        pm.effective(None).value == "paper"
        and app.send("GET", "/v1/permissions").json()["confirm_again"] is True
    )
    msg = app.send("PUT", "/v1/permissions", {"level": "approve"}).json()["error"]["message"]
    assert "1.00%" in msg  # the new limit is named before the user agrees
    assert app.send("PUT", "/v1/permissions", yes).json()["effective"] == "approve"
    assert app.send("GET", "/v1/permissions").json()["confirm_again"] is False


def test_beginners_practise_on_paper_for_14_days_and_skill_never_raises_risk(app: C) -> None:
    """T30: a beginner's real-money switch waits 14 days after setup unless they type the early phrase."""
    app.core.engine.live = RealAccount()
    app.send("PUT", "/v1/setup", {"experience": "new", "risk_capital_ok": True, "done": True})
    s = app.get("/v1/setup")
    assert s["skill"] == "Beginner" and s["paper_days_left"] == 14
    risk = app.core.engine.risk.ledger.state.settings.risk_per_trade
    assert risk == Decimal("0.0025")
    r = app.send("PUT", "/v1/permissions", {"level": "approve", "go_live_phrase": GO_LIVE_PHRASE})
    assert r.status_code == 409 and "14 days" in r.json()["error"]["message"]
    assert BEGINNER_EARLY_PHRASE in r.json()["error"]["message"]
    r = app.send("PUT", "/v1/permissions", {"level": "approve", "go_live_phrase": BEGINNER_EARLY_PHRASE})
    assert r.status_code == 200
    app.send("PUT", "/v1/setup", {"experience": "experienced"})  # changing level later: risk stays
    assert app.core.engine.risk.ledger.state.settings.risk_per_trade == risk
    assert app.get("/v1/setup")["paper_days_left"] == 0
    app.core.clock = lambda: TUESDAY + timedelta(days=20)
    app.send("PUT", "/v1/setup", {"experience": "new"})
    assert app.get("/v1/setup")["paper_days_left"] == 0  # the 14 days have passed


def test_small_account_check_warns_before_the_first_refusal(app: C) -> None:
    small = app.get("/v1/setup/check?capital=100")
    assert small["hint"] and "cent account" in small["hint"]
    gold = next(m for m in small["markets"] if m["symbol"] == "XAUUSD.m")
    assert gold["ok"] is False and Decimal(gold["min_risk"]) > Decimal(gold["allowed_risk"]) == Decimal(
        "0.50"
    )
    big = app.get("/v1/setup/check?capital=100000")
    assert big["hint"] is None and all(m["ok"] for m in big["markets"])


def test_watchlist_follows_the_markets_chosen() -> None:
    assert watchlist(["gold"]) == ["XAUUSD"]
    assert "BTCUSD" in watchlist(["crypto", "forex"]) and "EURUSD" in watchlist(["crypto", "forex"])
    assert watchlist([]) == watchlist(["stocks"]) and "XAUUSD" in watchlist([])


# ---------------------------------------------------------------- practice account on live prices


def live_feed() -> tuple[PaperBroker, Any]:
    specs = [s for s, *_ in demo_symbols()]
    live = PaperBroker(specs, PaperConfig(default_spread_points={"XAUUSD.m": 20}))
    return live, specs


def price(live: PaperBroker, symbol: str, bid: str, at: datetime) -> None:
    p = Decimal(bid)
    live.feed_bar(symbol, Bar(ts_open=at - timedelta(seconds=1), ts_close=at, open=p, high=p, low=p, close=p))


async def test_practice_trades_follow_live_prices_and_hit_their_stop() -> None:
    live, specs = live_feed()
    price(live, "XAUUSD.m", "2400.00", TUESDAY)
    paper = LivePaperBroker(live, specs)
    await paper.connect()
    paper.track("XAUUSD")  # unknown name: ignored
    paper.track("XAUUSD.m")
    assert [q.symbol for q in await paper.refresh()] == ["XAUUSD.m"]
    q = await paper.quote("XAUUSD.m")
    assert q.bid == Decimal("2400.00") and q.ask == Decimal("2400.20") and q.ts == TUESDAY
    assert await paper.refresh() == []  # same quote: nothing new
    ack = await paper.place(OrderIntent(client_order_id="c1", symbol="XAUUSD.m", side=Side.BUY, type=OrderType.MARKET,
                                        lots=Decimal("0.10"), stop_loss=Decimal("2390.00")))  # fmt: skip
    assert ack.ok and len(await paper.positions()) == 1
    price(live, "XAUUSD.m", "2395.00", TUESDAY + timedelta(seconds=1))
    await paper.refresh()
    assert len(await paper.positions()) == 1
    price(live, "XAUUSD.m", "2389.00", TUESDAY + timedelta(seconds=2))  # through the stop on the REAL price
    await paper.refresh()
    assert await paper.positions() == []
    assert (await paper.account()).balance < Decimal(10_000)
    assert await live.positions() == []  # nothing was ever sent to the live account


async def test_an_old_live_price_stays_old_so_closed_markets_look_closed() -> None:
    live, specs = live_feed()
    price(live, "BTCUSD.m", "98000", TUESDAY + timedelta(minutes=10))
    price(live, "XAUUSD.m", "2400.00", TUESDAY + timedelta(minutes=10))
    paper = LivePaperBroker(live, specs)
    paper.track("BTCUSD.m")
    await paper.refresh()  # paper clock is now TUESDAY + 10 min
    old = Decimal("2380.00")
    live.state.prices["XAUUSD.m"] = live.state.prices["XAUUSD.m"].model_copy(
        update={"bid": old, "ask": old + 1, "ts": TUESDAY}
    )  # gold last traded 10 minutes ago
    paper.track("XAUUSD.m")
    await paper.refresh()
    q = await paper.quote("XAUUSD.m")
    assert q.bid == old and q.ts == TUESDAY  # not re-stamped as fresh


async def test_fx_rates_come_from_live_quotes() -> None:
    live, specs = live_feed()
    price(live, "EURUSD.m", "1.10000", TUESDAY)
    paper = LivePaperBroker(live, specs)
    paper.track("EURUSD.m")
    await paper.refresh()
    q = await paper.quote("EURUSD.m")
    assert paper.rates.convert(Decimal(100), "EUR", "USD") == 100 * (q.bid + q.ask) / 2  # mid of bid/ask
    assert paper.rates.convert(Decimal(110), "USD", "EUR") == pytest.approx(Decimal(100), rel=Decimal("1e-6"))


def test_launcher_first_run_opens_on_practice_prices(tmp_path: Path) -> None:
    """``python -m app.api.run`` with an empty data folder: handshake, onboarding not done, practice prices."""
    import json
    import os
    import subprocess
    import sys
    import time

    import httpx

    env = os.environ | {"TC_HOME": str(tmp_path)}
    proc = subprocess.Popen([sys.executable, "-m", "app.api.run", "--port", "0"], cwd=Path(__file__).resolve().parents[2],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)  # fmt: skip
    try:
        assert proc.stdout is not None
        ready = json.loads(proc.stdout.readline())
        base, auth = f"http://127.0.0.1:{ready['port']}", {"Authorization": f"Bearer {ready['token']}"}
        for _ in range(100):
            try:
                summary = httpx.get(f"{base}/v1/summary", headers=auth).json()
                break
            except httpx.ConnectError:
                time.sleep(0.1)
        assert summary["setup_done"] is False and summary["source"]["kind"] == "demo"
        assert httpx.get(f"{base}/v1/setup", headers=auth).json()["onboarding"]["platform"] == "demo"
        assert (tmp_path / "state.db").exists() and (tmp_path / "practice").is_dir()
    finally:
        proc.kill()
        proc.wait(5)


# ---------------------------------------------------------------- markets quoted in another currency


def test_a_market_quoted_in_another_currency_can_be_planned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """USDJPY profits are in JPY: sizing needs a JPY->USD rate (MT5 demo crashed on USDCHF without one)."""
    from app.api import devserver
    from tests.factories import usdjpy

    extra = (usdjpy(symbol="USDJPY.m"), 150.0, 0.006, 15)
    monkeypatch.setattr(devserver, "demo_symbols", lambda: [*demo_symbols(), extra])
    core, _ = devserver.build(tmp_path, at=TUESDAY)
    asyncio.run(core.engine.paper.connect())
    auth = Auth()
    with TestClient(create_app(core, auth, hosts={"testserver"}), raise_server_exceptions=False) as c:
        touch_prices(core.engine.paper, TUESDAY)
        body = {"symbol": "USDJPY", "capital": "10000", "target_profit": "50", "time_limit": "PT8H"}
        r = c.post(
            "/v1/planner/run", headers={"Authorization": f"Bearer {auth.issue_app_token()}"}, json=body
        )
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["symbol"] == "USDJPY.m" and plan["currency"] == "USD"


@pytest.mark.parametrize("asked_by", ["plan", "autopilot"])
async def test_a_broker_trade_off_the_watchlist_gets_its_currency_rate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked_by: str
) -> None:
    """Outside Paper mode the plan is for the broker, but the rates come from the practice account: it must price USDJPY too."""
    from app.api import devserver
    from app.autopilot import Job
    from app.domain import AutonomyLevel, Timeframe, TradePlanRequest
    from tests.factories import usdjpy

    extra = (usdjpy(symbol="USDJPY.m"), 150.0, 0.006, 15)
    monkeypatch.setattr(devserver, "demo_symbols", lambda: [*demo_symbols(), extra])
    core, _ = devserver.build(tmp_path, at=TUESDAY)
    e = core.engine
    await e.paper.connect()
    touch_prices(e.paper, TUESDAY)
    practice = LivePaperBroker(e.paper, await e.paper.list_symbols())
    await practice.connect()
    e.live, e.paper, e.risk.fx = e.paper, practice, practice.rates
    e.permissions.set_account_mode(AutonomyLevel.APPROVE, TUESDAY)
    assert core.plans is not None and core.autopilot is not None
    if asked_by == "plan":
        req = TradePlanRequest(symbol="USDJPY.m", capital=Decimal(5000), target_profit=Decimal(40), time_limit=timedelta(hours=8))  # fmt: skip
        assert (await core.plans.plan(req))["venue"] != "paper"
    else:
        await core.autopilot.step(Job("s2_tsmom", "USDJPY.m", Timeframe.D1))
        await practice.refresh()  # the price loop does this every moment
    assert practice.rates.convert(Decimal(15000), "JPY", "USD") > 0


def test_live_paper_keeps_fx_pairs_priced_for_crosses_and_open_positions() -> None:
    """EURGBP money is in GBP, so GBPUSD must be priced too, also for a position reloaded after a restart."""
    from tests.factories import eurusd

    eurgbp = eurusd(symbol="EURGBP.m", quote="GBP", tick_value_ccy="GBP")
    live, specs = live_feed()
    paper = LivePaperBroker(live, [*specs, eurgbp])
    paper.track("EURUSD.m")
    assert paper.in_use() == {"EURUSD.m"}  # already in USD: no extra pair
    paper.track("EURGBP.m")
    assert paper.in_use() == {"EURUSD.m", "EURGBP.m", "GBPUSD.m"}
    paper.tracked.clear()  # a restart: nothing tracked, but the reloaded position still needs its rate
    paper.state.orders["o1"] = SimpleNamespace(symbol="EURGBP.m")  # type: ignore[assignment]
    assert paper.in_use() == {"EURGBP.m", "GBPUSD.m"}


def test_a_trading_plan_is_checked_saved_and_removed(app: C) -> None:
    plan = app.get("/v1/strategies/templates")[0]
    assert app.send("PUT", "/v1/setup", {"trading_plan": plan | {"entry": []}}).status_code == 422
    assert app.get("/v1/setup")["onboarding"]["trading_plan"] == {}
    r = app.send("PUT", "/v1/setup", {"trading_plan": plan})
    assert r.status_code == 200 and r.json()["onboarding"]["trading_plan"]["name"] == plan["name"]
    assert app.core.plans.user_plan["name"] == plan["name"]
    app.send("PUT", "/v1/setup", {"trading_plan": {}})
    assert app.core.plans.user_plan == {}


def test_plan_ideas_are_shown_on_paper_without_a_vote(app: C) -> None:
    before = app.get("/v1/analysis/EURUSD")["strategies"]
    # a tiny stop ends each trade at once, so there is a fresh entry on every candle
    always = {"name": "Always in", "entry": [{"if": "rsi_below", "n": 14, "level": 101}],
              "stop": {"mode": "atr", "mult": 0.05}, "risk": {"max_trades_per_day": 99}}  # fmt: skip
    app.send("PUT", "/v1/setup", {"trading_plan": always})
    after = app.get("/v1/analysis/EURUSD")["strategies"]
    mine = [s for s in after["signals"] if s["id"] == "user:always_in"]
    assert mine and mine[0]["status"] == "paper" and mine[0]["targets"]
    assert (after["verdict"], after["side"]) == (before["verdict"], before["side"])
