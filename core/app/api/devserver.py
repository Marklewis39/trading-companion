"""Demo server for building and testing the companion panel without MT5 (T29).

Runs the real API, engine, risk manager and planner on the PAPER broker, with made-up but realistic prices that
move every second. It never connects to a real account.

    python -m app.api.devserver [--port 8765] [--ui-origin http://localhost:5173]

It prints a link with the token in the URL *fragment* (``#token=…``): browsers never send the fragment to any
server, so the token stays on this PC. Open the link in the dev UI.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import random
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from app.connectors.base import InMemoryBarSource
from app.connectors.paper import PaperBroker, PaperConfig
from app.domain import AssetClass, Bar, StaticFxConverter, SwapMode, SymbolSpec, Timeframe, TradingHours
from app.execution import ExecutionEngine, PermissionStore
from app.journal import AuditLog, TradeJournal
from app.news.calendar import Calendar
from app.news.sources import Mt5CalendarFile
from app.planner.planner import Planner, PlannerOptions
from app.risk import RiskLedger, RiskManager
from app.strategies import REGISTRY, StatusStore

from . import golive_routes
from .auth import Auth
from .events import EventBus
from .feed import tick_data
from .glue import PlanService
from .newsfeed import attach_news, news_loop, on_quote
from .server import LOOPBACK, CoreServices, create_app, free_port
from .vault import MemoryBackend, Vault


def _spec(
    symbol: str, ac: AssetClass, base: str, digits: int, tick: str, contract: str, margin: str
) -> SymbolSpec:
    return SymbolSpec(symbol=symbol, asset_class=ac, base=base, quote="USD", tick_value_ccy="USD", digits=digits,
                      tick_size=Decimal(tick), tick_value=Decimal(tick) * Decimal(contract),
                      contract_size=Decimal(contract), lot_min=Decimal("0.01"), lot_max=Decimal(50),
                      lot_step=Decimal("0.01"), margin_rate=Decimal(margin), swap_mode=SwapMode.MONEY,
                      swap_long=Decimal(-5), swap_short=Decimal(1))  # fmt: skip


def demo_symbols() -> list[tuple[SymbolSpec, float, float, int]]:
    return [
        (_spec("XAUUSD.m", AssetClass.METAL, "XAU", 2, "0.01", "100", "0.05"), 2412.0, 0.011, 25),
        (_spec("EURUSD.m", AssetClass.FX, "EUR", 5, "0.00001", "100000", "0.0333333"), 1.0850, 0.005, 12),
        (_spec("GBPUSD.m", AssetClass.FX, "GBP", 5, "0.00001", "100000", "0.0333333"), 1.2700, 0.006, 15),
        (_spec("US30.m", AssetClass.INDEX, "US30", 1, "0.1", "1", "0.05"), 43800.0, 0.009, 30),
        (
            _spec("BTCUSD.m", AssetClass.CRYPTO_CFD, "BTC", 2, "0.01", "1", "0.5").model_copy(
                update={
                    "trading_hours": TradingHours.ALWAYS
                }  # like the MT5 connector: crypto CFDs trade at weekends
            ),
            98000.0,
            0.03,
            3000,
        ),
    ]


def _walk(
    rng: random.Random, price: float, daily_vol: float, tf: Timeframe, n: int, end: datetime, digits: int
) -> list[Bar]:
    step_vol = daily_vol * math.sqrt(tf.delta / timedelta(days=1))
    closes = [price]
    for _ in range(n - 1):
        closes.append(closes[-1] / math.exp(rng.gauss(0, step_vol)))  # walk backwards from the current price
    closes.reverse()
    out = []
    prev = closes[0]
    t = end - tf.delta * n
    q = Decimal(1).scaleb(-digits)
    for c in closes:
        hi = max(prev, c) * (1 + abs(rng.gauss(0, step_vol / 2)))
        lo = min(prev, c) * (1 - abs(rng.gauss(0, step_vol / 2)))
        out.append(Bar(ts_open=t, ts_close=t + tf.delta, open=Decimal(prev).quantize(q), high=Decimal(hi).quantize(q),
                       low=Decimal(lo).quantize(q), close=Decimal(c).quantize(q), tick_volume=100))  # fmt: skip
        prev, t = c, t + tf.delta
    return out


def build(
    data_dir: Path,
    seed: int = 7,
    at: datetime | None = None,
    *,
    shared_dir: Path | None = None,
    vault: Vault | None = None,
) -> tuple[CoreServices, list[tuple[SymbolSpec, float, float, int]]]:
    """``at`` freezes the clock (tests); otherwise the real time is used, so markets close at weekends.

    ``shared_dir`` holds the risk limits and permissions when they are shared with the real-price setup (T23 launcher);
    the practice account, journal and audit stay in ``data_dir``."""
    shared = shared_dir or data_dir
    clock: Callable[[], datetime] = (lambda: at) if at is not None else (lambda: datetime.now(UTC))
    rng = random.Random(seed)
    now = clock().replace(second=0, microsecond=0)
    symbols = demo_symbols()
    source = InMemoryBarSource()
    for spec, price, vol, _ in symbols:
        for tf, n in (
            (Timeframe.M5, 2000),
            (Timeframe.M15, 2000),
            (Timeframe.H1, 2000),
            (Timeframe.H4, 1500),
            (Timeframe.D1, 500),
        ):
            source.add(spec.symbol, tf, _walk(rng, price, vol, tf, n, now, spec.digits))
    fast = random.Random(seed + 1)  # its own generator, so the slower candles above stay the same
    for spec, price, vol, _ in symbols:
        source.add(spec.symbol, Timeframe.M1, _walk(fast, price, vol, Timeframe.M1, 2000, now, spec.digits))
    # FX rates from the made-up starting prices, so markets quoted in another currency (USDJPY) can be sized in USD
    fx = StaticFxConverter(
        {(s.base, s.quote): Decimal(str(p)) for s, p, _, _ in symbols if s.asset_class is AssetClass.FX}
    )
    paper = PaperBroker([s for s, *_ in symbols],
                        PaperConfig(starting_balance=Decimal(5000), default_spread_points={s.symbol: sp for s, _, _, sp in symbols}),
                        bars=source, fx=fx)  # fmt: skip
    for spec, price, _, _ in symbols:
        q = Decimal(1).scaleb(-spec.digits)
        p = Decimal(price).quantize(q)
        paper.feed_bar(
            spec.symbol, Bar(ts_open=now - timedelta(minutes=1), ts_close=now, open=p, high=p, low=p, close=p)
        )
    ledger = RiskLedger(shared / "ledger.sqlite")
    risk = RiskManager(ledger, fx=fx)
    perms = PermissionStore("main" if shared_dir else "demo", shared / "permissions.sqlite")
    engine = ExecutionEngine(
        live=None,
        paper=paper,
        risk=risk,
        permissions=perms,
        data_dir=data_dir,
        clock=clock,
        strategy_status=StatusStore(data_dir / "strategy_status.json", managed=REGISTRY),
    )
    calendar = None
    cal_file = Mt5CalendarFile()
    if (
        cal_file.path.exists()
    ):  # the user's own MT5 calendar export, if present (local file, nothing sent anywhere)
        calendar = Calendar(cal_file)
    plans = PlanService(engine=engine, planner=Planner(risk, PlannerOptions(paths=4000, optimiser_paths=1000)),
                        calendar=calendar, clock=clock, watchlist=["XAUUSD", "EURUSD", "GBPUSD", "US30", "BTCUSD"])  # fmt: skip
    core = CoreServices(engine=engine, journal=TradeJournal(data_dir / "state.db"), audit=AuditLog(data_dir / "state.db"),
                        vault=vault or Vault(MemoryBackend(), data_dir / "state.db"), bus=EventBus(), plans=plans,
                        clock=clock)  # fmt: skip
    attach_news(plans, data_dir, core.vault, core.bus, network=False)  # T08: the news gate; sources off here
    golive_routes.attach(core, data_dir, shared_dir)
    return core, symbols


def touch_prices(paper: PaperBroker, now: datetime | None = None) -> None:
    """Re-stamp every demo price with the current time (keeps quotes fresh when no tick loop runs)."""
    now = now or datetime.now(UTC)
    for symbol, q in list(paper.state.prices.items()):
        p = q.bid
        paper.feed_bar(
            symbol, Bar(ts_open=now - timedelta(seconds=1), ts_close=now, open=p, high=p, low=p, close=p)
        )


async def tick_loop(
    core: CoreServices, symbols: list[tuple[SymbolSpec, float, float, int]], seed: int = 11
) -> None:
    """Move prices every second (a 1-minute-vol random walk) and stream them."""
    rng = random.Random(seed)
    paper = core.engine.paper
    assert isinstance(paper, PaperBroker)
    while True:
        now = datetime.now(UTC)
        for spec, _, vol, _ in symbols:
            last = paper.state.prices[spec.symbol].bid
            q = Decimal(1).scaleb(-spec.digits)
            step = vol * math.sqrt(1 / 86400) * 4
            new = (last * Decimal(math.exp(rng.gauss(0, step)))).quantize(q)
            hi, lo = max(last, new), min(last, new)
            paper.feed_bar(
                spec.symbol,
                Bar(ts_open=now - timedelta(seconds=1), ts_close=now, open=last, high=hi, low=lo, close=new),
            )
            quote = await paper.quote(spec.symbol)
            core.bus.publish_tick(spec.symbol, tick_data(quote))
            on_quote(core.plans, spec.symbol, quote.bid, quote.ask, now)
            core.feed.add(quote)
        await asyncio.sleep(1)


async def main(port: int, ui_origin: str, data_dir: Path) -> None:
    port = port or free_port()  # 0: any free port (the desktop window reads it from the ready line)
    import uvicorn

    core, symbols = build(data_dir)
    if core.plans and core.plans.calendar:
        with contextlib.suppress(Exception):
            await core.plans.calendar.refresh()
    if core.plans is not None:
        attach_news(core.plans, data_dir, core.vault, core.bus, network=True)
    await core.engine.paper.connect()
    auth = Auth()
    token = auth.issue_app_token()
    app = create_app(core, auth, hosts={f"{LOOPBACK}:{port}", f"localhost:{port}"},
                     origins={ui_origin, "tauri://localhost", "http://tauri.localhost"})  # fmt: skip
    # same handshake as serve(): the desktop shell reads this line from the pipe (stdout is not a log)
    sys.stdout.write(json.dumps({"event": "ready", "port": port, "token": token}) + "\n")
    sys.stdout.write(f"Open the panel: {ui_origin}/#token={token}\n")
    sys.stdout.flush()
    tasks = [asyncio.create_task(tick_loop(core, symbols)), asyncio.create_task(core.engine.run(interval=2))]
    if core.plans is not None:
        tasks.append(asyncio.create_task(news_loop(core.plans)))
        tasks.append(asyncio.create_task(core.plans.copier().run()))
    if core.autopilot is not None:
        tasks.append(asyncio.create_task(core.autopilot.run()))
    try:
        await uvicorn.Server(uvicorn.Config(app, host=LOOPBACK, port=port, access_log=False, log_level="warning",
                                            lifespan="off")).serve()  # fmt: skip
    finally:
        for t in tasks:
            t.cancel()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765, help="0 = any free port")
    ap.add_argument("--ui-origin", default="http://localhost:5173")
    ap.add_argument("--data", type=Path, default=Path(tempfile.gettempdir()) / "tc-demo")
    a = ap.parse_args()
    a.data.mkdir(parents=True, exist_ok=True)
    asyncio.run(main(a.port, a.ui_origin, a.data))
