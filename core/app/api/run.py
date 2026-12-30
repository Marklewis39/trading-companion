"""The real launcher (T23): what the desktop window starts.

    python -m app [--port 0] [--ui-origin http://localhost:5173] [--headless]

- Data lives in ``~/.trading-companion`` (``$TC_HOME``): risk limits, permissions, onboarding answers, journal.
- If onboarding chose MetaTrader 5, it attaches to the MT5 terminal already open and logged in on this PC (the
  password is never asked for or stored here). Practice trades then use the broker's real symbols and prices
  (``LivePaperBroker``). A REAL-money MT5 account is connected read-only: the connector refuses to trade it.
- Otherwise (or if MT5 cannot be reached) it runs on made-up practice prices and says so in the panel.

It prints one line, ``{"event":"ready","port":…,"token":…}``, on stdout for the window; everything else goes to
stderr.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.bridges.mt5_guard import TradeGuard
from app.bridges.mt5_panel import ChartPanel
from app.config import default_data_dir, load_config
from app.connectors.manual import ManualConnector
from app.connectors.mt5.terminals import terminal_running
from app.connectors.paper import LivePaperBroker, PaperConfig, SqliteStateStore
from app.execution import ExecutionEngine, PermissionStore
from app.execution.shadow import ShadowLog
from app.execution.store import OrderStore
from app.journal import AuditLog, TradeJournal
from app.news.calendar import Calendar
from app.news.sources import Mt5CalendarFile
from app.planner.planner import Planner
from app.platforms import PLATFORMS, connect, has_account
from app.risk import RiskLedger, RiskManager
from app.strategies import REGISTRY, StatusStore

from . import golive_routes, system
from . import headless as server_mode
from .events import EventBus
from .feed import FEED_INTERVAL, tick_data
from .glue import PlanError, PlanService
from .newsfeed import attach_news, news_loop, on_quote
from .server import APP_ORIGINS, CoreServices, serve
from .setup import SetupStore, watchlist
from .vault import MemoryBackend, Vault, keyring_backend

log = logging.getLogger("app.run")


def calendar() -> Calendar | None:
    f = Mt5CalendarFile()  # the user's own MT5 calendar export (local file; nothing is sent anywhere)
    return Calendar(f) if f.path.exists() else None


def vault(data_dir: Path) -> Vault:
    try:
        backend = keyring_backend()  # Windows Credential Manager
    except Exception:
        backend = MemoryBackend()
    return Vault(backend, data_dir / "state.db")


async def connect_mt5(terminal: str | None) -> tuple[Any, dict[str, Any]]:
    from app.connectors.mt5 import Mt5Connector, Mt5Settings

    mt5 = Mt5Connector(Mt5Settings(terminal_path=terminal))  # allow_live stays False: real money is read-only
    await asyncio.wait_for(mt5.connect(), timeout=90)
    acct = await mt5.account()
    kind = "demo" if mt5.is_demo else "REAL money, read-only" if mt5.is_real else "contest"
    return mt5, {
        "kind": "mt5",
        "label": f"MT5 {kind} · {acct.account_id}",
        "demo": mt5.is_demo,
        "real": mt5.is_real,
        "account": acct.account_id,
    }


async def build_live(
    data_dir: Path, setup: SetupStore, conn: Any, source: dict[str, Any], *, reconnect: bool = False
) -> tuple[CoreServices, list[Callable[[], Coroutine[Any, Any, None]]]]:
    from app.bridges.overlay import OverlayWriter

    cfg = load_config(data_dir / "config.toml")
    mt5 = source["kind"] == "mt5"
    # every other platform has its own practice account, journal and risk counters: they can differ in size, currency
    # and markets. Limits, permissions, keys and the emergency STOP file are shared.
    home = data_dir if mt5 else data_dir / "platforms" / str(source["home"])
    home.mkdir(parents=True, exist_ok=True)
    live = conn if has_account(conn) else None  # a price connection without an account: practice trades only
    specs = await conn.list_symbols()
    paper = LivePaperBroker(
        conn,
        specs,
        PaperConfig(
            account_id="paper",
            currency=cfg.account_currency if mt5 else str(source["currency"]),
            starting_balance=Decimal(str(cfg.paper.starting_balance)),
        ),
        store=SqliteStateStore(home / "paper.sqlite"),
        stream=not mt5,
    )
    await paper.connect()
    # one set of FX rates, fed by live quotes, for sizing USDCHF, EURGBP, ... in the account currency
    risk = RiskManager(
        RiskLedger(data_dir / "ledger.sqlite", "state" if mt5 else str(source["home"]), per_account=True),
        fx=paper.rates,
    )
    if isinstance(conn, ManualConnector):
        conn.fx = paper.rates
    perms = PermissionStore("main", data_dir / "permissions.sqlite")
    status = StatusStore(data_dir / "strategy_status.json", managed=REGISTRY)
    engine = ExecutionEngine(live=live, paper=paper, risk=risk, permissions=perms, data_dir=home, stop_dirs=(data_dir,),
                             strategy_status=status, store=OrderStore(home / "orders.sqlite"),
                             live_account=str(source["account"]), shadow=ShadowLog(home / "shadow.sqlite"))  # fmt: skip
    login = str(source["account"]).rsplit(":", 1)[-1]  # account_id is "server:login"
    plans = PlanService(engine=engine, planner=Planner(risk), calendar=calendar(),
                        overlay=OverlayWriter(login=login) if mt5 else None,
                        watchlist=watchlist(list(setup.state.markets)))  # fmt: skip
    if not mt5:
        plans.watchlist = await watchable(plans, conn, str(source["kind"]))
    core = CoreServices(engine=engine, journal=TradeJournal(home / "state.db"), audit=AuditLog(home / "state.db"),
                        vault=vault(data_dir), bus=EventBus(), plans=plans, setup=setup, source=source)  # fmt: skip

    async def mirror() -> None:
        """Real prices into the practice account (stops/targets trigger on them) and out to the panel."""
        while True:
            t0 = time.perf_counter()
            wait = FEED_INTERVAL
            try:
                if isinstance(conn, ManualConnector):
                    paper.track(*(p.symbol for p in conn.book.positions.values()))
                for q in await paper.refresh():
                    if isinstance(conn, ManualConnector):
                        conn.seen(q)
                    core.bus.publish_tick(q.symbol, tick_data(q))
                    on_quote(core.plans, q.symbol, q.bid, q.ask, q.ts)
                    core.feed.add(q)
                core.bus.flush_ticks()
                core.feed.read_done(time.perf_counter() - t0)
            except Exception as e:  # platform busy or reconnecting: try again in a second
                log.debug("price read failed: %s", type(e).__name__)
                wait = 1.0
            await asyncio.sleep(wait)

    extra: list[Callable[[], Coroutine[Any, Any, None]]] = [mirror]
    if mt5:
        may = (lambda: True) if reconnect else terminal_running
        extra.append(
            lambda: server_mode.keep_connected(conn, str(source["account"]), engine, may_connect=may)
        )
    elif not mt5:  # over the internet: lines drop, so always watch them
        account = (await conn.account()).account_id if live is not None else None
        name = PLATFORMS[str(source["kind"])].name
        extra.append(lambda: server_mode.keep_connected(conn, account, engine, name=name))
    return core, extra


async def watchable(plans: PlanService, conn: Any, kind: str) -> list[str]:
    """The user's markets that exist on this platform, or the platform's own short list."""
    out = []
    for w in plans.watchlist:
        with contextlib.suppress(PlanError):
            out.append(await plans.resolve(conn, w))
    return out or list(PLATFORMS[kind].watch)


def build_practice(
    data_dir: Path, setup: SetupStore, source: dict[str, Any]
) -> tuple[CoreServices, list[Callable[[], Coroutine[Any, Any, None]]]]:
    from .devserver import build, tick_loop

    practice = (
        data_dir / "practice"
    )  # made-up prices: keep their trades and journal apart from real-price ones
    practice.mkdir(parents=True, exist_ok=True)
    core, symbols = build(practice, seed=int(datetime.now(UTC).timestamp()) % 1000, shared_dir=data_dir,
                          vault=vault(data_dir))  # fmt: skip
    core.engine.stop_dirs = (data_dir,)  # a STOP file in the main folder counts here too
    core.setup = setup
    core.source = source
    if core.plans is not None:
        core.plans.watchlist = watchlist(list(setup.state.markets))
        core.plans.user_plan = setup.state.trading_plan
        core.plans.calendar = calendar()
    return core, [lambda: tick_loop(core, symbols)]


async def main(port: int, ui_origin: str | None, *, headless: bool = False) -> None:
    data_dir = default_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    needs_check = system.before_start(data_dir)
    setup = SetupStore(data_dir / "state.db")
    source: dict[str, Any] = {"kind": "demo", "label": "Practice prices (made up)"}
    built = None
    if setup.state.platform == "mt5":
        try:
            terminal = setup.state.mt5_terminal
            if headless:
                mt5, source = await server_mode.connect_patiently(lambda: connect_mt5(terminal))
            else:
                mt5, source = await connect_mt5(terminal)
            built = await build_live(data_dir, setup, mt5, source, reconnect=headless)
        except Exception as e:
            log.warning("MT5 connection failed: %s", type(e).__name__)
            source = source | {"error": f"Could not connect to MetaTrader 5: {e}"}
    elif setup.state.platform in PLATFORMS:
        chosen = PLATFORMS[setup.state.platform]
        try:
            conn, source = await connect(chosen.id, setup.state.platform_settings, vault(data_dir), data_dir)
            built = await build_live(data_dir, setup, conn, source)
        except Exception as e:
            log.warning("%s connection failed: %s", chosen.id, type(e).__name__)
            why = str(e) or "no answer in time"
            source = {"kind": "demo", "label": "Practice prices (made up)",
                      "error": f"Could not connect to {chosen.name}: {why}"}  # fmt: skip
    if built is None:
        built = build_practice(data_dir, setup, source)
    core, extra = built
    core.home = data_dir
    if core.golive is None:
        golive_routes.attach(core, data_dir)
    if core.alerts is not None:
        extra = [*extra, core.alerts.run]
    if core.autopilot is not None:
        if "error" in source:  # made-up prices only because the platform is missing: strategies wait
            core.autopilot.pause(f"Waiting: {source['error']}")
        else:
            extra = [*extra, core.autopilot.run]
            if core.plans is not None and core.plans.overlay is not None:
                login = core.plans.overlay.login
                extra = [*extra, ChartPanel(core.plans, core.autopilot, login).run,
                         TradeGuard(core.autopilot, login).run]  # fmt: skip
    if "error" in source and setup.state.platform == "mt5" and os.environ.get("TC_SHELL"):
        path = setup.state.mt5_terminal
        extra = [*extra, lambda: server_mode.restart_when_ready(lambda: connect_mt5(path), terminal_running)]
    if core.plans is not None and core.plans.calendar is not None:
        with contextlib.suppress(Exception):
            await core.plans.calendar.refresh()
    if core.plans is not None:  # T08: news gate, shock detector, headline sources the user switched on
        attach_news(core.plans, data_dir, core.vault, core.bus, network=True)
        plans = core.plans
        extra = [*extra, lambda: news_loop(plans)]
    await core.engine.paper.connect()
    if needs_check:
        core.engine.holds[system.HOLD] = "The system check after the update has not finished yet"
        extra = [*extra, lambda: system.check_after_update(core, data_dir)]
    origins = set(APP_ORIGINS) | ({ui_origin} if ui_origin else set())
    if headless:
        origins |= {f"http://localhost:{port}", f"http://127.0.0.1:{port}"}
        log.info("server mode on port %d; the access link is made from headless.token", port)
        await serve(core, port=port, origins=origins, extra=extra, token=server_mode.token(data_dir),
                    ui=server_mode.ui_folder())  # fmt: skip
    else:
        await serve(core, port=port, origins=origins, extra=extra)


if __name__ == "__main__":
    from app.__main__ import main as command_line

    raise SystemExit(command_line())
