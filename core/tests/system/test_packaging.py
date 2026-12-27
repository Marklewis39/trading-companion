"""T25: system check, backup and restore, server mode, crash reports, one core per folder."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import sqlite3
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from app import backup, crash, selftest, single, version
from app.api import headless, system
from app.api.auth import Auth
from app.api.devserver import build
from app.api.server import create_app
from app.api.vault import CredentialKind, MemoryBackend, Vault
from app.connectors.errors import ConnectionLost
from app.connectors.mt5 import Mt5Connector, Mt5Settings
from app.connectors.mt5 import mapping as m
from app.domain import RiskSettings
from app.execution import OrderState
from app.risk import RiskLedger
from tests.connectors.fake_mt5 import FakeMt5

TUESDAY = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[3]


# ---------------------------------------------------------------- system check


def test_system_check_passes_and_says_what_it_does_not_prove() -> None:
    r = selftest.run()
    assert r.ok, r.text()
    assert [s.id for s in r.stages] == ["data", "strategy", "risk", "broker", "journal", "stop", "clock"]
    assert r.view()["note"] == selftest.NOTE and "nothing about whether a strategy makes money" in r.text()


def test_system_check_notices_broken_risk_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.risk import RiskManager

    real = RiskManager.evaluate

    def lax(self: Any, req: Any, ctx: Any, *a: Any, **k: Any) -> Any:
        return real(self, req, ctx, *a, **k).model_copy(
            update={"approved": True, "lots": req.lots or Decimal("0.01")}
        )

    monkeypatch.setattr(RiskManager, "evaluate", lax)
    stages = {s.id: s.status for s in selftest._pipeline()}
    assert "fail" in stages.values() and stages["journal"] == "fail"


async def test_connection_and_calendar_stages() -> None:
    class Dead:
        async def account(self) -> None:
            raise ConnectionLost("x")

    assert (await selftest.connection_stage(Dead(), {})).status == "fail"
    assert (await selftest.connection_stage(None, {"error": "no MT5"})).status == "warn"
    assert (await selftest.connection_stage(None, {})).status == "pass"
    assert selftest.calendar_stage(None).status == "warn"


async def test_orders_to_the_connected_account_wait_for_the_check_after_an_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert system.before_start(tmp_path)  # first start
    core, _ = build(tmp_path / "p" if (tmp_path / "p").mkdir() is None else tmp_path, at=TUESDAY)
    core.home = tmp_path
    core.engine.holds[system.HOLD] = "not finished"
    bad = selftest.Report([selftest.Stage("risk", "Risk limits", "fail", "x")])
    good = selftest.Report([selftest.Stage("risk", "Risk limits", "pass", "x")])

    async def result(r: selftest.Report) -> selftest.Report:
        return r

    monkeypatch.setattr(selftest, "run_all", lambda *a: result(bad))
    await system.check_after_update(core, tmp_path)
    assert core.engine.holds and system.before_start(tmp_path)  # failed: checked again next time
    monkeypatch.setattr(selftest, "run_all", lambda *a: result(good))
    await system.check_after_update(core, tmp_path)
    assert not core.engine.holds and not system.before_start(tmp_path)
    (tmp_path / "build.json").write_text('{"version": "0.0.9", "code": null}')
    assert system.before_start(tmp_path)  # an update
    assert list((tmp_path / "backups").glob("before-update-*.zip"))


async def test_a_held_order_is_not_sent_to_the_live_account() -> None:
    from app.execution.engine import ExecutionEngine

    sent: list[str] = []
    order = SimpleNamespace(paper=False, reasons=[], move=lambda s, *a: sent.append(s.value))
    engine = SimpleNamespace(holds={"c": "connection lost"}, clock=lambda: TUESDAY, _log=lambda *a, **k: None)
    await ExecutionEngine._send(engine, order)  # type: ignore[arg-type]
    assert sent == [OrderState.REJECTED.value] and order.reasons == ["connection lost"]


# ---------------------------------------------------------------- backup and restore


def _home(folder: Path, note: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(folder / "state.db") as db:
        db.execute("create table journal_entries (position_id text primary key, body text)")
        db.execute("insert into journal_entries values ('1', ?)", (note,))
    db.close()
    v = Vault(MemoryBackend(), folder / "state.db")
    v.store(CredentialKind.LLM_API_KEY, f"key of {note}", "sk-something-secret-wxyz")
    v.db.close()
    (folder / "config.toml").write_text('account_currency = "EUR"\n')
    (folder / "practice").mkdir(exist_ok=True)
    (folder / "practice" / "strategy_status.json").write_text("{}")
    (folder / "headless.token").write_text("t" * 43)
    return folder


def _notes(folder: Path) -> list[str]:
    db = sqlite3.connect(folder / "state.db")
    try:
        return [b for (b,) in db.execute("select body from journal_entries")]
    finally:
        db.close()


def test_backup_moves_the_journal_to_a_new_pc_without_keys(tmp_path: Path) -> None:
    old, new = _home(tmp_path / "old", "old pc"), _home(tmp_path / "new", "new pc")
    blob = backup.create(old)
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        everything = b"".join(z.read(n) for n in z.namelist())
        assert set(z.namelist()) == {
            "state.db",
            "config.toml",
            "practice/strategy_status.json",
            "backup.json",
        }
    assert b"wxyz" not in everything and b"key of" not in everything and b"t" * 43 not in everything
    (new / "permissions.sqlite").write_bytes(b"x")
    backup.park(new, blob)
    assert _notes(new) == ["new pc"]  # nothing changes before the restart
    assert backup.apply_pending(new) and not backup.apply_pending(new)
    assert _notes(new) == ["old pc"] and not (new / "permissions.sqlite").exists()
    v = Vault(MemoryBackend(), new / "state.db")
    assert [r.label for r in v.refs()] == ["key of new pc"]  # this PC's own saved keys stay usable
    v.db.close()
    (saved,) = (new / "backups").glob("before-restore-*.zip")
    backup.check(saved.read_bytes())


def test_a_backup_cannot_loosen_the_risk_limits_at_once(tmp_path: Path) -> None:
    for name, risk in (("old", "0.02"), ("new", "0.005")):
        (tmp_path / name).mkdir()
        led = RiskLedger(tmp_path / name / "ledger.sqlite")
        led.state.settings = RiskSettings(risk_per_trade=Decimal(risk))
        led.state.losses_today = 2 if name == "new" else 0
        led.save()
        led.db.close()
    backup.park(tmp_path / "new", backup.create(tmp_path / "old"))
    assert backup.apply_pending(tmp_path / "new")
    led = RiskLedger(tmp_path / "new" / "ledger.sqlite")
    assert led.state.settings.risk_per_trade == Decimal("0.005") and "risk_per_trade" in led.state.pending
    assert led.state.losses_today == 2
    led.db.close()


def _zip(members: dict[str, bytes], **manifest: Any) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, b in members.items():
            z.writestr(n, b)
        z.writestr("backup.json", json.dumps({"format": 1, "files": list(members)} | manifest))
    return buf.getvalue()


@pytest.mark.parametrize("blob", [
    b"not a zip", _zip({"../evil.json": b"{}"}), _zip({"practice/../../x.json": b"{}"}), _zip({"C:/x/config.toml": b""}),
    _zip({"permissions.sqlite": b""}), _zip({"headless.token": b"x"}), _zip({"state.db": b"garbage" * 500}),
    _zip({"config.toml": b""}, files=["config.toml", "state.db"]), _zip({}, format=2),
    _zip({"ledger.sqlite": b"nope" * 400}),
], ids=range(10))  # fmt: skip
def test_bad_backups_are_refused(tmp_path: Path, blob: bytes) -> None:
    with pytest.raises(backup.BackupError):
        backup.park(tmp_path, blob)
    assert not list(tmp_path.iterdir())
    (tmp_path / backup.PENDING).write_bytes(
        blob
    )  # swapped on disk after the check: skipped, the app still starts
    assert not backup.apply_pending(tmp_path) and not list(tmp_path.iterdir())


def test_system_endpoints(tmp_path: Path) -> None:
    (tmp_path / "practice").mkdir()
    core, _ = build(tmp_path / "practice", at=TUESDAY)
    core.home = tmp_path
    auth = Auth()
    h = {"Authorization": f"Bearer {auth.issue_app_token()}"}
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<p>panel</p>")
    with TestClient(create_app(core, auth, hosts={"testserver"}, ui=ui), raise_server_exceptions=False) as c:
        assert "panel" in c.get("/").text and c.get("/v1/system").status_code == 401
        assert c.get("/", headers={"host": "evil.example"}).status_code == 403
        assert c.get("/v1/system", headers=h).json()["version"] == version.VERSION
        assert c.post("/v1/system/check", headers=h, json={}).json()["ok"]
        made = Path(c.post("/v1/system/backup", headers=h, json={}).json()["file"])
        body = {"content": base64.b64encode(made.read_bytes()).decode()}
        assert c.post("/v1/system/restore", headers=h, json=body).json()["restart_needed"]
        assert c.get("/v1/system", headers=h).json()["restore_waiting"]
        assert c.post("/v1/system/restore", headers=h, json={"content": "!!!!"}).status_code == 422


# ---------------------------------------------------------------- server mode


def test_the_access_link_survives_a_restart(tmp_path: Path) -> None:
    t = headless.token(tmp_path)
    assert len(t) >= 40 and headless.token(tmp_path) == t
    a = Auth()
    a.accept_app_token(t)
    assert a.principal(t) is not None and a.principal(t + "x") is None


async def test_lost_mt5_is_reconnected_and_orders_wait() -> None:
    class Live:
        def __init__(self) -> None:
            self.connected, self.up, self.who, self.connects = True, False, "srv:1", 0

        async def account(self) -> Any:
            if not self.connected or not self.up:
                raise ConnectionLost("gone")
            return SimpleNamespace(account_id=self.who)

        async def connect(self) -> None:
            self.connects += 1
            if not self.up:
                raise ConnectionLost("still gone")
            self.connected = True

        async def disconnect(self) -> None:
            self.connected = False

    live, engine, seen = Live(), SimpleNamespace(holds={}), []

    async def sleep(_: float) -> None:
        seen.append(dict(engine.holds))
        if len(seen) == 3:
            live.up, live.who = True, "srv:2"  # back, but someone logged in to another account
        if len(seen) == 5:
            live.who = "srv:1"
        if len(seen) == 8:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await headless.keep_connected(live, "srv:1", engine, sleep=sleep)  # type: ignore[arg-type]
    assert all(s for s in seen[:5]) and "account the app started with" in seen[3]["connection"]
    assert not seen[-1] and live.connects >= 4


async def test_a_closed_mt5_is_not_opened_behind_the_users_back() -> None:
    connects, naps, opened = [], [], [False]

    class Live:
        connected = False

        async def connect(self) -> None:
            connects.append(1)
            self.connected = True

        async def account(self) -> Any:
            return SimpleNamespace(account_id="srv:1")

        async def disconnect(self) -> None:
            self.connected = False

    engine = SimpleNamespace(holds={})

    async def sleep(_: float) -> None:
        naps.append(dict(engine.holds))
        if len(naps) == 3:
            assert not connects and "lost" in engine.holds["connection"]
            opened[0] = True  # the user opens MetaTrader again
        if len(naps) == 4:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await headless.keep_connected(Live(), "srv:1", engine, may_connect=lambda: opened[0], sleep=sleep)  # type: ignore[arg-type]
    assert connects == [1] and not engine.holds


async def test_made_up_prices_end_when_mt5_is_ready() -> None:
    state = {"open": False, "logged_in": False, "tries": 0, "closed": 0, "naps": 0}

    class Live:
        async def disconnect(self) -> None:
            state["closed"] += 1

    async def connect() -> Any:
        state["tries"] += 1
        if not state["logged_in"]:
            raise ConnectionLost("not logged in")
        return Live(), {}

    async def sleep(_: float) -> None:
        state["naps"] += 1
        if state["naps"] == 3:
            assert state["tries"] == 0, "a closed MetaTrader is left alone"
            state["open"] = True
        if state["naps"] == 5:
            state["logged_in"] = True

    with pytest.raises(SystemExit) as stop:
        await headless.restart_when_ready(connect, lambda: bool(state["open"]), sleep=sleep)
    assert stop.value.code == headless.RESTART and state["tries"] == 3 and state["closed"] == 1


async def test_mt5_is_awaited_after_a_reboot() -> None:
    tries, waits = [], []

    async def connect() -> str:
        tries.append(1)
        if len(tries) < 4:
            raise ConnectionLost("starting")
        return "ok"

    async def sleep(s: float) -> None:
        waits.append(s)

    assert await headless.connect_patiently(connect, sleep) == "ok"
    assert len(waits) == 3 and max(waits) <= 60


async def test_switching_mt5_to_a_real_account_stops_trading() -> None:
    fake = FakeMt5()
    c = Mt5Connector(Mt5Settings(), api=fake)
    await c.connect()
    try:
        assert await c._trade_guard("a") is None
        fake.account.trade_mode = m.ACCOUNT_TRADE_MODE_REAL  # the user logs in to another account inside MT5
        ack = await c._trade_guard("a")
        assert ack is not None and "REAL-money" in ack.message
    finally:
        await c.disconnect()


# ---------------------------------------------------------------- the rest


def test_crash_reports_hold_no_private_data(tmp_path: Path) -> None:
    try:
        raise RuntimeError(
            "login 12345678 at C:\\Users\\jane\\x, jane@example.com, api_key=abcd1234 token: Zx9Zx9Zx9Zx9Zx9Zx9Zx9"
        )
    except RuntimeError as e:
        text = crash.write(tmp_path, type(e), e, e.__traceback__).read_text("utf-8")
    assert "RuntimeError" in text and "test_crash_reports" in text
    for private in ("12345678", "jane", "abcd1234", "Zx9Zx9"):
        assert private not in text
    for _ in range(crash.KEEP + 3):
        crash.write(tmp_path, ValueError, ValueError("x"), None)
    assert len(list(tmp_path.glob("crash-*"))) == crash.KEEP


def test_only_one_core_per_folder(tmp_path: Path) -> None:
    single.take(tmp_path)
    code = "import sys; from pathlib import Path; from app import single\ntry: single.take(Path(sys.argv[1]))\nexcept single.AlreadyRunning: sys.exit(3)"
    cmd = [sys.executable, "-c", code, str(tmp_path)]
    try:
        assert subprocess.run(cmd, cwd=ROOT / "core", check=False).returncode == 3
    finally:
        single.release()
    assert subprocess.run(cmd, cwd=ROOT / "core", check=False).returncode == 0


def test_one_version_number_everywhere() -> None:
    tauri = json.loads((ROOT / "desktop/src-tauri/tauri.conf.json").read_text("utf-8"))["version"]
    npm = json.loads((ROOT / "desktop/package.json").read_text("utf-8"))["version"]
    toml = re.search(r'^version = "(.+)"', (ROOT / "core/pyproject.toml").read_text("utf-8"), re.M)
    cargo = re.search(r'^version = "(.+)"', (ROOT / "desktop/src-tauri/Cargo.toml").read_text("utf-8"), re.M)
    assert toml and cargo and {tauri, npm, toml[1], cargo[1]} == {version.VERSION}


def test_packaged_builds_use_the_code_hash_they_were_built_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.lab.backtest.engine import code_version

    from_source = code_version()
    (tmp_path / "build.json").write_text(json.dumps({"version": version.VERSION, "code": "abc"}))
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    version.build_info.cache_clear()
    code_version.cache_clear()
    try:
        assert code_version() == "abc" != from_source
    finally:
        monkeypatch.undo()
        version.build_info.cache_clear()
        code_version.cache_clear()


def test_windows_are_created_only_in_async_commands() -> None:
    """Tauri on Windows freezes when a synchronous command creates a window (the dashboard did, in 0.1.0)."""
    src = (Path(__file__).resolve().parents[3] / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(
        "utf-8"
    )
    makers = [
        c for c in src.split("#[tauri::command]")[1:] if "WebviewWindowBuilder::new" in c.split("\n}\n")[0]
    ]
    assert makers and all(c.lstrip().startswith("async fn") for c in makers)


# ---------------------------------------------------------------- newer versions


async def test_update_check_compares_versions_and_survives_being_offline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def answer(v: object) -> None:
        def fetch() -> object:
            if isinstance(v, Exception):
                raise v
            return v

        monkeypatch.setattr(system, "_fetch_latest", fetch)

    monkeypatch.setattr(system, "VERSION", "0.9.0")
    answer({"tag_name": "v0.10.0", "html_url": "https://example.test/r"})  # 10 is newer than 9
    got = await system.update_info()
    assert got["newer"] and got["url"] == "https://example.test/r" and "0.10.0" in got["text"]
    for tag in ("v0.9.0", "v0.8.9", ""):
        answer({"tag_name": tag})
        assert not (await system.update_info())["newer"]
    answer(None)
    assert (await system.update_info())["ok"]
    answer(OSError("offline"))
    assert not (await system.update_info())["ok"]
