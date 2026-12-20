"""Choosing a platform (T06): the launcher, separate accounts, the setup endpoints and manual mode end to end."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from app import backup, platforms
from app.api import run
from app.api.auth import Auth
from app.api.devserver import demo_symbols
from app.api.server import create_app
from app.api.setup import SetupStore
from app.api.vault import CredentialKind, MemoryBackend, Vault
from app.connectors.manual import ManualConnector
from app.connectors.paper import PaperBroker, PaperConfig
from app.domain import AutonomyLevel, Bar
from app.risk import RiskLedger

GOLD = "XAUUSD.m"


def feed(bid: str = "2400.00") -> PaperBroker:
    b = PaperBroker([s for s, *_ in demo_symbols()], PaperConfig(default_spread_points={GOLD: 20}))
    push(b, bid)
    return b


def push(b: PaperBroker, bid: str) -> None:
    now, p = datetime.now(UTC), Decimal(bid)
    b.feed_bar(
        GOLD, Bar(ts_open=now - timedelta(milliseconds=1), ts_close=now, open=p, high=p, low=p, close=p)
    )


def test_every_platform_is_described_and_asks_only_for_known_things() -> None:
    v = Vault(MemoryBackend())
    v.store(CredentialKind.EXCHANGE_API_KEY, "x", "abcdefgh1234")
    rows = platforms.describe(v)
    assert {r["id"] for r in rows} == set(platforms.PLATFORMS)
    crypto = next(r for r in rows if r["id"] == "crypto")
    assert crypto["secrets"][0]["saved"] == "…1234" and "abcdefgh" not in str(rows)
    p = platforms.PLATFORMS["crypto"]
    assert p.settings({"exchange": "nonsense", "api_key": "leak"}) == {"exchange": "binance", "access": "prices", "market": "spot"}  # fmt: skip
    assert p.missing(p.settings({"access": "testnet"}), v) == ["API secret"]
    assert p.missing(p.settings({}), v) == []


async def test_a_missing_key_is_said_before_anything_connects(tmp_path: Path) -> None:
    r = await platforms.test("crypto", {"access": "real"}, Vault(MemoryBackend()), tmp_path)
    assert r == {"ok": False, "message": "Still needed: API key, API secret."}


def test_risk_counters_are_per_platform_but_limits_and_the_kill_switch_are_shared(tmp_path: Path) -> None:
    f, now = tmp_path / "ledger.sqlite", datetime(2026, 12, 15, 12, tzinfo=UTC)
    main = RiskLedger(f)
    main.roll(now, Decimal(100_000))
    main.change_settings(main.settings.model_copy(update={"risk_per_trade": Decimal("0.001")}), now)
    small = RiskLedger(f, "manual-deriv")
    small.roll(now, Decimal(500))
    assert small.drawdown_pct(Decimal(500)) == 0  # not a 99% loss
    assert small.settings.risk_per_trade == Decimal("0.001")
    small.set_kill_switch(True)
    again = RiskLedger(f)
    assert again.state.kill_switch and again.state.peak_equity == 100_000


def test_backups_hold_the_other_platforms_books(tmp_path: Path) -> None:
    home = tmp_path / "platforms" / "manual-deriv"
    home.mkdir(parents=True)
    ManualConnector(feed(), home / "manual.sqlite").save()
    sqlite3.connect(tmp_path / "state.db").close()
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("create table x (y)")
    blob = backup.create(tmp_path)
    assert "platforms/manual-deriv/manual.sqlite" in backup.check(blob)["files"]
    assert not backup._allowed("platforms/../state.db") and not backup._allowed("platforms/a/b/state.db")


@pytest.fixture
def manual_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(run, "vault", lambda d: Vault(MemoryBackend(), d / "state.db"))
    prices = feed()
    (tmp_path / "platforms" / "manual-deriv").mkdir(parents=True)
    conn = ManualConnector(prices, tmp_path / "platforms" / "manual-deriv" / "manual.sqlite")
    source = platforms._source("manual", "manual-deriv", "Manual mode", "manual")

    async def make() -> Any:
        await conn.connect()
        await conn.set_account(balance=Decimal(10_000))
        core, extra = await run.build_live(tmp_path, SetupStore(tmp_path / "state.db"), conn, source)
        await core.engine.paper.connect()
        return core, extra

    core, extra = asyncio.run(make())
    auth = Auth()
    h = {"Authorization": f"Bearer {auth.issue_app_token()}"}
    with TestClient(create_app(core, auth, hosts={"testserver"}), raise_server_exceptions=False) as c:

        def call(method: str, path: str, body: Any = None) -> Any:
            push(prices, str(prices.state.prices[GOLD].bid))  # keep the price fresh
            return c.request(method, path, headers=h, json=body)

        yield call, core, prices, tmp_path, extra


def test_a_manual_trade_goes_from_ticket_to_journal(manual_app: Any) -> None:
    call, core, prices, home, extra = manual_app
    assert len(extra) == 2 and core.plans.watchlist and all("." in w for w in core.plans.watchlist)
    assert not (home / "paper.sqlite").exists()  # this platform has its own practice account
    core.engine.permissions.set_account_mode(AutonomyLevel.APPROVE, core.clock())
    from app.domain import Side
    from app.risk import TradeRequest

    async def ask() -> Any:
        o = await core.engine.submit(TradeRequest(symbol=GOLD, side=Side.BUY, stop=Decimal("2390"), target=Decimal("2425")))  # fmt: skip
        return await core.engine.approve(o.client_order_id)

    order = asyncio.run(ask())
    assert order.state.value == "acked", order.reasons
    view = call("GET", "/v1/manual").json()
    (t,) = view["tickets"]
    assert (
        Decimal(t["risk"]) <= 10_000 * core.engine.risk.settings.risk_per_trade and "BUY XAUUSD" in t["text"]
    )
    assert (
        call("POST", f"/v1/manual/tickets/{t['id']}:done", {"price": "2300"}).status_code == 409
    )  # past the stop
    r = call("POST", f"/v1/manual/tickets/{t['id']}:done", {"price": "2400.60"})
    assert r.status_code == 200 and r.json()["tickets"] == [] and order.state.value == "filled"
    pid = r.json()["positions"][0]["id"]
    kill = call("POST", "/v1/killswitch", {"close_positions": True}).json()["venues"]["live"]
    assert kill["to_do"] == [pid] and kill["closed"] == []  # says the truth: the user must close it
    (c,) = call("GET", "/v1/manual").json()["tickets"]
    assert c["text"].startswith("CLOSE XAUUSD")
    push(prices, "2410.00")
    r = call("POST", f"/v1/manual/tickets/{c['id']}:done", {"price": "2409.90", "profit": "12.34"})
    assert (
        r.status_code == 200 and r.json()["positions"] == [] and r.json()["account"]["balance"] == "10012.34"
    )
    (rec,) = core.journal.trades()
    assert rec.net == Decimal("12.34") and rec.tags["venue"] == "live" and "real" not in rec.tags


def test_the_contract_and_balance_are_the_users_own(manual_app: Any) -> None:
    call, *_ = manual_app
    c = call("GET", f"/v1/manual/contracts/{GOLD}").json()
    assert c["contract_size"] == "100" and c["own"] is False
    assert call("PUT", f"/v1/manual/contracts/{GOLD}", {"contract_size": "10", "lot_min": "0.1", "lot_step": "0.1"}).status_code == 200  # fmt: skip
    assert call("GET", f"/v1/manual/contracts/{GOLD}").json()["own"] is True
    assert (
        call("PUT", "/v1/manual/account", {"balance": "250", "currency": "EUR"}).json()["account"]["currency"]
        == "EUR"
    )
    assert call("GET", "/v1/manual/contracts/NOPE").status_code == 404


def test_changing_the_platform_goes_back_to_paper_and_never_keeps_a_key(manual_app: Any) -> None:
    call, core, *_ = manual_app
    core.engine.permissions.set_account_mode(AutonomyLevel.APPROVE, core.clock())
    r = call("PUT", "/v1/setup", {"platform": "crypto", "platform_settings": {"exchange": "okx", "key": "SECRET123"}}).json()  # fmt: skip
    assert (
        r["restart_needed"]
        and "SECRET123" not in str(r)
        and r["onboarding"]["platform_settings"]["exchange"] == "okx"
    )
    assert core.engine.permissions.effective(None) is AutonomyLevel.PAPER
    assert call("PUT", "/v1/setup", {"platform": "telegram"}).status_code == 422
    assert call("POST", "/v1/setup/test", {"platform": "nope"}).status_code == 422
    names = {p["id"] for p in call("GET", "/v1/setup").json()["platforms"]}
    assert {"deriv", "crypto", "manual"} <= names


async def test_alpaca_and_ctrader_connect_with_the_saved_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.alpaca import connector as alpaca
    from app.connectors.ctrader import CTraderConnector
    from tests.connectors.test_alpaca import FakeAlpaca
    from tests.connectors.test_ctrader import FakeCTrader

    v = Vault(MemoryBackend())
    assert "Key ID" in (await platforms.test("alpaca", {}, v, tmp_path))["message"]
    v.store(CredentialKind.ALPACA_KEY_ID, "x", "PK12345678")
    v.store(CredentialKind.ALPACA_SECRET, "x", "abcdefgh1234")
    given: list[tuple[str, str]] = []

    def http(key_id: str, secret: str) -> FakeAlpaca:
        given.append((key_id, secret))
        return FakeAlpaca()

    monkeypatch.setattr(alpaca, "Http", http)
    monkeypatch.setattr(alpaca.AlpacaConnector, "disconnect", lambda self: asyncio.sleep(0))
    r = await platforms.test("alpaca", {}, v, tmp_path)
    assert (
        r["ok"]
        and r["markets"] == 2
        and "paper account" in r["label"]
        and given == [("PK12345678", "abcdefgh1234")]
    )

    server = FakeCTrader()
    made = CTraderConnector.__init__

    def init(self: Any, *a: Any, **kw: Any) -> None:
        made(self, *a, **kw, dial=server.dial)

    monkeypatch.setattr(CTraderConnector, "__init__", init)
    for kind, value in (("ID", "client-id-1"), ("SECRET", "client-secret"), ("ACCESS", "expired-token"), ("REFRESH", "refresh-token")):  # fmt: skip
        name = f"CTRADER_{'CLIENT_' if kind in ('ID', 'SECRET') else ''}{kind}{'_TOKEN' if kind in ('ACCESS', 'REFRESH') else ''}"
        v.store(CredentialKind[name], "x", value)
    monkeypatch.setattr(server, "answer", _with_long_tokens(server))
    r = await platforms.test("ctrader", {}, v, tmp_path)
    assert r["ok"] and r["balance"] == "10000.00" and r["label"] == "cTrader · demo account"
    assert v.latest(CredentialKind.CTRADER_ACCESS_TOKEN) == "fresh-access-token"  # the renewed one is kept


def _with_long_tokens(server: Any) -> Any:
    plain = server.answer

    def answer(kind: int, p: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        if kind == 2173:
            server.token = "fresh-access-token"
            return True, {"accessToken": server.token, "refreshToken": "fresh-refresh-token"}
        result: tuple[bool, dict[str, Any]] = plain(kind, p)
        return result

    return answer


async def test_metatrader_4_gets_its_helper_and_connects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors import mt4
    from tests.connectors.fake_mt4 import FakeMt4

    v = Vault(MemoryBackend())
    monkeypatch.setenv("TC_MT5_FILES", str(tmp_path))
    monkeypatch.setattr(mt4, "install", lambda: [tmp_path])
    r = await platforms.test("mt4", {}, v, tmp_path)
    assert not r["ok"] and "drag TradeBridge" in r["message"]
    monkeypatch.setattr(mt4, "install", lambda: [])
    assert "No MetaTrader 4 was found" in (await platforms.test("mt4", {}, v, tmp_path))["message"]
    fake = FakeMt4(tmp_path / "TradingCompanion" / "mt4").start()
    r = await platforms.test("mt4", {}, v, tmp_path)
    fake.stop()
    assert r["ok"] and r["balance"] == "10000.0" and r["label"] == "MetaTrader 4 · demo account"
