from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import socket
from collections.abc import Iterator
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api import Auth, CredentialKind, MemoryBackend, Vault
from app.api import server as srv
from app.api.auth import EXTENSION_ID, EXTENSION_SCOPES
from app.api.openapi import SCHEMA_FILE, render
from app.api.server import PORTS, CoreServices, create_app, free_port
from app.domain import AutonomyLevel
from app.journal import AuditLog, AuditType, TradeJournal
from tests.execution.test_execution import QUOTE_TIME, broker, engine

EXT = "abcdefghijklmnopabcdefghijklmnop"  # Chrome extension id format
SECRET = "sk-test-0123456789abcdefSECRET"


class Ctx:
    def __init__(self, client: TestClient, core: CoreServices, auth: Auth, token: str) -> None:
        self.client, self.core, self.auth, self.token = client, core, auth, token

    def h(self, token: str | None = None, **extra: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token or self.token}", **extra}

    def get(self, path: str, token: str | None = None, **kw: Any) -> Any:
        return self.client.get(path, headers=self.h(token), **kw)

    def post(self, path: str, body: Any = None, token: str | None = None) -> Any:
        return self.client.post(path, headers=self.h(token), json=body)

    def put(self, path: str, body: Any, token: str | None = None) -> Any:
        return self.client.put(path, headers=self.h(token), json=body)

    def pair(self) -> str:
        code = self.post("/v1/pairing/start", {"extension_id": EXT}).json()["code"]
        r = self.client.post("/v1/pairing/complete", json={"extension_id": EXT, "code": code})
        assert r.status_code == 200, r.text
        return str(r.json()["token"])


def make(tmp_path: Path, mode: AutonomyLevel = AutonomyLevel.APPROVE) -> Ctx:
    e = asyncio.run(engine(tmp_path, mode, live=broker()))
    audit = AuditLog(tmp_path / "state.db")
    core = CoreServices(engine=e, journal=TradeJournal(tmp_path / "state.db"), audit=audit,
                        vault=Vault(MemoryBackend(), tmp_path / "state.db"), clock=lambda: QUOTE_TIME)  # fmt: skip
    auth = Auth()
    token = auth.issue_app_token()
    client = TestClient(create_app(core, auth, hosts={"testserver"}), raise_server_exceptions=False)
    return Ctx(client, core, auth, token)


@pytest.fixture
def api(tmp_path: Path) -> Iterator[Ctx]:
    c = make(tmp_path)
    with c.client:
        yield c


ORDER = {"symbol": "EURUSD", "side": "buy", "stop": "1.07800", "target": "1.08400", "atr": "0.00100"}


# ---------------------------------------------------------------- tokens and scopes


def test_no_token_is_401_with_a_structured_error(api: Ctx) -> None:
    r = api.client.get("/v1/positions")
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"
    assert api.get("/v1/positions", token="wrong-token").status_code == 401
    assert api.get("/v1/health").json()["status"] == "ok"


def test_extension_token_can_read_and_approve_but_never_change_settings(api: Ctx) -> None:
    """Acceptance: extension token → 403 on settings, permissions, keys, trading."""
    ext = api.pair()
    assert api.get("/v1/positions", token=ext).status_code == 200
    forbidden = [
        api.put("/v1/settings", {"settings": {}}, token=ext),
        api.put("/v1/permissions", {"level": "auto"}, token=ext),
        api.get("/v1/credentials", token=ext),
        api.post("/v1/credentials", {"kind": "data_api_key", "label": "x", "value": SECRET}, token=ext),
        api.post("/v1/orders", ORDER, token=ext),
        api.post("/v1/trading:resume", {}, token=ext),
        api.post("/v1/planner/p1:send", {"paper": True}, token=ext),
        api.get("/v1/pairing", token=ext),
        api.post("/v1/pairing/start", {"extension_id": EXT}, token=ext),
    ]
    assert [r.status_code for r in forbidden] == [403] * len(forbidden)
    coid = api.post("/v1/orders", ORDER).json()["client_order_id"]
    assert api.post(f"/v1/approvals/{coid}:approve", token=ext).json()["state"] == "filled"
    # T24: it may also simulate (no planner in this test: 503, not 403) and stop everything
    plan = {"symbol": "EURUSD", "capital": "1000", "target_profit": "20", "time_limit": "PT8H"}
    assert api.post("/v1/planner/run", plan, token=ext).status_code == 503
    assert api.post("/v1/killswitch", {}, token=ext).status_code == 200


def test_an_unpaired_extension_may_only_send_its_code(api: Ctx) -> None:
    """Chrome sends the extension's Origin with the code, before the app knows that extension."""
    origin = {"Origin": f"chrome-extension://{EXT}"}

    def send(code: str) -> Any:
        body = {"extension_id": EXT, "code": code}
        return api.client.post("/v1/pairing/complete", json=body, headers=origin)

    assert send("123456").json()["error"]["code"] == "bad_origin", "no code on the screen: not even that"
    code = api.post("/v1/pairing/start", {"extension_id": EXT}).json()["code"]
    assert api.client.get("/v1/health", headers=api.h(**origin)).status_code == 403
    r = send(code)
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == origin["Origin"]
    assert api.get("/v1/pairing").json()["paired"] == [EXT]


def test_a_pairing_survives_a_restart_and_unpairing_is_final(tmp_path: Path) -> None:
    store = tmp_path / "pairings.json"
    first = Auth(store=store)
    token = first.complete_pairing(EXT, first.start_pairing(EXT))
    assert token and token not in store.read_text(encoding="utf-8")
    again = Auth(store=store)
    p = again.principal(token)
    assert p is not None and p.scopes == EXTENSION_SCOPES and again.paired() == [EXT]
    again.revoke(f"extension:{EXT}")
    assert Auth(store=store).principal(token) is None
    store.write_text("[broken", encoding="utf-8")
    assert Auth(store=store).paired() == []


def test_the_extension_finds_the_app_on_fixed_ports() -> None:
    first = free_port()
    assert first in PORTS
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", first))
        assert free_port() != first


def test_the_extension_asks_for_little_and_has_the_known_id() -> None:
    root = Path(__file__).resolve().parents[3] / "desktop" / "extension" / "public"
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256(base64.b64decode(manifest["key"])).hexdigest()[:32]
    assert "".join(chr(97 + int(c, 16)) for c in digest) == EXTENSION_ID
    assert manifest["permissions"] == ["sidePanel", "storage"]
    assert manifest["host_permissions"] == ["http://127.0.0.1/*"]
    sites = manifest["optional_host_permissions"]
    assert sites and all(s.startswith("https://*.") and s.count("*") == 2 for s in sites)
    assert "content_scripts" not in manifest and "scripting" not in json.dumps(manifest)


def test_pairing_codes_are_single_use_and_limited(api: Ctx) -> None:
    code = api.post("/v1/pairing/start", {"extension_id": EXT}).json()["code"]
    wrong = "000000" if code != "000000" else "111111"
    assert (
        api.client.post("/v1/pairing/complete", json={"extension_id": EXT, "code": wrong}).status_code == 403
    )
    other = "ponmlkjihgfedcbaponmlkjihgfedcba"
    assert (
        api.client.post("/v1/pairing/complete", json={"extension_id": other, "code": code}).status_code == 403
    )
    assert (
        api.client.post("/v1/pairing/complete", json={"extension_id": EXT, "code": code}).status_code == 200
    )
    assert (
        api.client.post("/v1/pairing/complete", json={"extension_id": EXT, "code": code}).status_code == 403
    )  # used
    # extension origin is allowed only after pairing, and revoked on unpair
    assert api.client.get("/v1/health", headers=api.h(Origin=f"chrome-extension://{EXT}")).status_code == 200
    api.client.delete(f"/v1/pairing/{EXT}", headers=api.h())
    assert api.client.get("/v1/health", headers=api.h(Origin=f"chrome-extension://{EXT}")).status_code == 403


def test_pairing_expires(tmp_path: Path) -> None:
    t = [0.0]
    auth = Auth(clock=lambda: t[0])
    code = auth.start_pairing(EXT)
    t[0] = 121
    assert auth.complete_pairing(EXT, code) is None
    code = auth.start_pairing(EXT)
    for _ in range(5):
        auth.complete_pairing(EXT, "999999" if code != "999999" else "888888")
    assert auth.complete_pairing(EXT, code) is None  # 6th try: locked


# ---------------------------------------------------------------- browser attacks


def test_dns_rebinding_and_foreign_origins_are_refused(api: Ctx) -> None:
    r = api.client.get("/v1/health", headers=api.h(Host="evil.example:8080"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "bad_host"
    r = api.client.get("/v1/health", headers=api.h(Origin="https://evil.example"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "bad_origin"
    r = api.client.get("/v1/health", headers=api.h(Origin="tauri://localhost"))
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "tauri://localhost"
    pre = api.client.options(
        "/v1/orders", headers={"Origin": "tauri://localhost", "Access-Control-Request-Method": "POST"}
    )
    assert pre.status_code == 204 and "Authorization" in pre.headers["access-control-allow-headers"]


def test_body_size_limit(api: Ctx) -> None:
    r = api.client.post(
        "/v1/orders", headers=api.h(**{"Content-Type": "application/json"}), content=b"x" * (65 * 1024)
    )
    assert r.status_code == 413


def test_validation_errors_are_structured(api: Ctx) -> None:
    r = api.post("/v1/orders", {"symbol": "EURUSD"})
    assert (
        r.status_code == 422
        and r.json()["error"]["code"] == "invalid_request"
        and "side" in r.json()["error"]["message"]
    )


# ---------------------------------------------------------------- secrets


def test_api_never_returns_a_stored_secret(api: Ctx) -> None:
    """Acceptance: store a key, then call every GET endpoint; the key never comes back."""
    r = api.post("/v1/credentials", {"kind": "exchange_api_key", "label": "Binance testnet", "value": SECRET})
    assert r.status_code == 201 and r.json()["hint"] == "…CRET" and SECRET not in r.text
    ref = r.json()["id"]
    assert api.core.vault.reveal(ref) == SECRET  # still usable inside the core
    api.post("/v1/orders", ORDER)
    bodies = []
    for route in api.client.app.app.routes:  # type: ignore[attr-defined]
        methods = getattr(route, "methods", set()) or set()
        if "GET" in methods and "{" not in route.path and route.path.startswith("/v1"):
            bodies.append(api.get(route.path).text)
    bodies.append(api.get("/v1/bars/EURUSD").text)
    assert len(bodies) > 10 and all(SECRET not in b for b in bodies)
    api.core.audit.db.commit()
    assert (
        SECRET.encode()
        not in (Path(api.core.audit.db.execute("pragma database_list").fetchone()[2])).read_bytes()
    )
    assert api.client.delete(f"/v1/credentials/{ref}", headers=api.h()).status_code == 200
    with pytest.raises(KeyError):
        api.core.vault.reveal(ref)


def test_no_endpoint_can_reveal() -> None:
    src = Path(srv.__file__).read_text(encoding="utf-8")
    assert "reveal(" not in src


# ---------------------------------------------------------------- approvals, settings, permissions, kill switch


def test_approve_and_reject_flow_with_rate_limit(api: Ctx) -> None:
    a = api.post("/v1/orders", ORDER).json()
    assert a["state"] == "awaiting_approval"
    assert [o["client_order_id"] for o in api.get("/v1/approvals").json()] == [a["client_order_id"]]
    assert (
        api.post(f"/v1/approvals/{a['client_order_id']}:reject", {"note": "not today"}).json()["state"]
        == "cancelled"
    )
    assert api.post(f"/v1/approvals/{a['client_order_id']}:approve").status_code == 409
    assert api.post("/v1/approvals/nope:approve").status_code == 404
    codes = [api.post("/v1/approvals/nope:approve").status_code for _ in range(10)]
    assert codes[-1] == 429 and api.get("/v1/approvals").json() == []


def test_settings_changes_are_audited_and_looser_ones_wait(api: Ctx) -> None:
    cur = api.get("/v1/settings").json()["settings"]
    body = cur | {"risk_per_trade": "0.02", "max_trades_per_day": 2}
    r = api.put("/v1/settings", {"settings": body}).json()
    assert "risk_per_trade" in r["waiting_24h"] and "max_trades_per_day" in r["applied_now"]
    (ev,) = api.core.audit.events(type_=AuditType.SETTING_CHANGED)
    assert ev["by"] == "app" and ev["changes"]["max_trades_per_day"]["to"] == 2


def test_auto_mode_lock_is_enforced_through_the_api(api: Ctx) -> None:
    r = api.put("/v1/permissions", {"level": "auto"})
    assert r.status_code == 409 and "30 days" in r.json()["error"]["message"]
    assert (
        api.put("/v1/permissions", {"level": "auto", "typed_phrase": "I understand the risks"}).json()[
            "effective"
        ]
        == "auto"
    )
    assert api.get("/v1/permissions").json()["state"]["account"] == "auto"


def test_kill_switch_closes_everything_and_is_rate_limited(api: Ctx) -> None:
    api.put("/v1/permissions", {"level": "auto", "typed_phrase": "I understand the risks"})
    assert api.post("/v1/orders", ORDER).json()["state"] == "filled"
    r = api.post("/v1/killswitch", {"close_positions": True}).json()
    assert r["kill_switch"] and len(r["venues"]["live"]["closed"]) == 1
    assert api.get("/v1/positions").json() == [] and api.get("/v1/health").json()["kill_switch"]
    assert api.post("/v1/orders", ORDER).json()["state"] == "rejected"
    assert [api.post("/v1/killswitch", {}).status_code for _ in range(3)][-1] == 429


def test_planner_needs_market_data(api: Ctx) -> None:
    assert api.post("/v1/planner/run", {}).status_code in (422, 503)


def test_journal_export_saves_a_spreadsheet(api: Ctx) -> None:
    r = api.post("/v1/journal/export", {}).json()
    assert r["trades"] == 0 and Path(r["path"]).read_text(encoding="utf-8-sig").startswith(
        "position_id,symbol"
    )


def test_journal_endpoint_has_the_weekly_review(api: Ctx) -> None:
    api.post("/v1/orders", {"symbol": "EURUSD", "side": "buy"})  # no stop: rejected, journaled
    j = api.get("/v1/journal").json()
    assert j["trades"] == [] and "Why I said no" in j["review"]
    assert api.get("/v1/signals").json()[0]["taken"] is False


# ---------------------------------------------------------------- live stream


def test_stream_needs_a_token_and_delivers_order_events(api: Ctx) -> None:
    with api.client.websocket_connect("/v1/stream") as ws:
        ws.send_json({"token": "bad"})
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == 4401
    with api.client.websocket_connect("/v1/stream") as ws:
        ws.send_json({"token": api.token})
        assert ws.receive_json()["kind"] == "hello"
        api.post("/v1/orders", ORDER)
        kinds = [ws.receive_json()["kind"] for _ in range(2)]
        assert kinds == ["signal", "approval_request"]


def test_stream_refuses_foreign_websites(api: Ctx) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        api.client.websocket_connect("/v1/stream", headers={"Origin": "https://evil.example"}) as ws,
    ):
        ws.receive_json()


def test_ticks_are_throttled() -> None:
    t = [0.0]
    bus = srv.EventBus(clock=lambda: t[0])
    q = bus.subscribe()
    assert bus.publish_tick("EURUSD", {"bid": "1"}) and not bus.publish_tick("EURUSD", {"bid": "2"})
    t[0] = 0.3
    assert bus.publish_tick("EURUSD", {"bid": "3"}) and q.qsize() == 2


# ---------------------------------------------------------------- start-up and schema


def test_serve_binds_loopback_and_hands_over_port_and_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn

    seen: dict[str, Any] = {}

    async def fake_serve(self: uvicorn.Server) -> None:
        seen["host"], seen["port"], seen["access_log"] = (
            self.config.host,
            self.config.port,
            self.config.access_log,
        )

    monkeypatch.setattr(uvicorn.Server, "serve", fake_serve)
    c = make(tmp_path)
    out = io.StringIO()
    with redirect_stdout(out):
        asyncio.run(srv.serve(c.core))
    hello = json.loads(out.getvalue())
    assert seen == {"host": "127.0.0.1", "port": hello["port"], "access_log": False}
    assert hello["event"] == "ready" and len(hello["token"]) >= 40


def test_openapi_schema_file_is_current() -> None:
    """Drift check: regenerate with `python -m app.api.openapi` after changing the API."""
    assert SCHEMA_FILE.exists() and SCHEMA_FILE.read_text(encoding="utf-8") == render()


def test_vault_rejects_obviously_incomplete_keys() -> None:
    with pytest.raises(ValueError):
        Vault(MemoryBackend()).store(CredentialKind.DATA_API_KEY, "x", "short")
