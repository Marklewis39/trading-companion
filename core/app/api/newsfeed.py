"""Wires T08's news protection into the running app.

- The event-risk filter becomes the risk manager's news gate: calendar no-trade windows, strategies that the
  validation lab found worse around news, pauses after shocks and breaking news, the spread backstop, and the
  fail-closed rule (no fresh calendar → no new forex/metal/index trades in Approve and Auto modes).
- The news monitor watches the user's markets: quotes become 1-minute bars for the shock detector; the headline
  sources the user switched on are polled; alerts go to the panel and the dashboard.
- Keys come from the vault (write-only); nothing is fetched unless its source is switched on in Settings.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.data.live import SpreadTracker
from app.domain import Side, SymbolSpec, canonical_symbol
from app.execution import Action
from app.news.headlines import AlpacaNews, CryptoPanic, Gdelt, MassiveNews, NewsSource, central_bank_sources
from app.news.monitor import NewsMonitor, NewsSettings, NewsStore, gpr_lookup
from app.news.risk import EventRiskFilter, event_sensitive_strategies
from app.news.tagger import HeadlineTagger, anthropic_completer

from .vault import CredentialKind, Vault

if TYPE_CHECKING:
    from .events import EventBus
    from .glue import PlanService

log = logging.getLogger("app.news")
CALENDAR_EVERY = timedelta(minutes=30)


def settings_path(data_dir: Path) -> Path:
    return data_dir / "news_settings.json"


def sources_for(s: NewsSettings, vault: Vault | None) -> tuple[list[NewsSource], list[str]]:
    """The headline sources to poll, and a note for each one switched on but missing its key."""
    out: list[NewsSource] = []
    missing: list[str] = []
    if s.central_banks:
        out += central_bank_sources()
    if s.gdelt:
        out.append(Gdelt())

    def key(kind: CredentialKind) -> str | None:
        return vault.latest(kind) if vault is not None else None

    if s.alpaca:
        kid, sec = key(CredentialKind.ALPACA_KEY_ID), key(CredentialKind.ALPACA_SECRET)
        out += [AlpacaNews(kid, sec)] if kid and sec else []
        missing += [] if kid and sec else ["Alpaca News needs your key id and secret"]
    if s.massive:
        k = key(CredentialKind.MASSIVE_API_KEY)
        out += [MassiveNews(k)] if k else []
        missing += [] if k else ["Massive news needs your API key"]
    if s.cryptopanic:
        k = key(CredentialKind.CRYPTOPANIC_TOKEN)
        out += [CryptoPanic(k)] if k else []
        missing += [] if k else ["CryptoPanic needs your free token"]
    return out, missing


def attach_news(plans: PlanService, data_dir: Path, vault: Vault | None, bus: EventBus | None = None,
                *, network: bool = True) -> NewsMonitor:  # fmt: skip
    """Make the news gate and the monitor and plug them into the risk manager and the plan service.
    ``network=False`` (tests, the demo server's build) keeps every headline source off."""
    engine = plans.engine
    settings = NewsSettings.load(settings_path(data_dir))
    spreads = SpreadTracker()

    def spec(symbol: str) -> SymbolSpec | None:  # asset class decides the fail-closed calendar rule
        specs: dict[str, SymbolSpec] = getattr(engine.paper, "_specs", {})
        return specs.get(symbol) or next(
            (v for k, v in specs.items() if canonical_symbol(k) == canonical_symbol(symbol)), None
        )

    gate = EventRiskFilter(calendar=plans.calendar, spreads=spreads, specs=spec,
                           mode=lambda: engine.permissions.effective(None).value)  # fmt: skip
    gate.settings = gate.settings.model_copy(
        update={"sensitive_window": timedelta(hours=settings.sensitive_window_hours)}
    )
    with contextlib.suppress(Exception):
        gate.event_sensitive = event_sensitive_strategies(plans.lab().approvals())
    engine.risk.news = gate

    def notify(event: str, text: str, data: dict[str, Any]) -> None:
        if bus is not None:
            bus.publish("news", {"event": event, "text": text} | data)

    key = (
        vault.latest(CredentialKind.LLM_API_KEY)
        if (vault is not None and settings.ai_tagging and network)
        else None
    )
    tagger = HeadlineTagger(data_dir / "news.db", completer=anthropic_completer(key) if key else None,
                            daily_cap_usd=settings.daily_ai_budget_usd)  # fmt: skip
    sources, missing = sources_for(settings, vault) if network else ([], [])
    mon = NewsMonitor(store=NewsStore(data_dir / "news.db"), tagger=tagger, watched=lambda: plans.watch_symbols(),
                      risk=gate, calendar=plans.calendar, sources=sources, settings=settings, clock=plans.clock,
                      notify=notify, price=plans.mid_price, check_stops=lambda s: stop_warnings(plans, s),
                      reduce=lambda s: reduce_intraday(plans, s), gpr=gpr_lookup(data_dir / "gpr_daily.csv"))  # fmt: skip
    mon.errors.update({m.split(" needs")[0]: m for m in missing})
    plans.news = mon
    plans.spreads = spreads
    return mon


def apply_settings(plans: PlanService, data_dir: Path, vault: Vault | None, new: NewsSettings) -> NewsMonitor:
    new.save(settings_path(data_dir))
    old = plans.news
    mon = attach_news(plans, data_dir, vault, bus=None, network=True)
    if old is not None:  # keep the live state: pauses, detectors, alert throttle
        mon.notify, mon._detectors, mon._builder = old.notify, old._detectors, old._builder
        mon._active, mon._last_alert = old._active, old._last_alert
        if old.risk is not None and mon.risk is not None:
            mon.risk._cooldowns = old.risk._cooldowns
    return mon


def on_quote(
    plans: PlanService | None, symbol: str, bid: Decimal, ask: Decimal, at: datetime | None = None
) -> None:
    """Every live tick: spread history for the backstop, and 1-minute bars for the shock detector."""
    if plans is None or plans.news is None:
        return
    at = at or datetime.now(UTC)
    if plans.spreads is not None and plans.spread_second.get(symbol) != int(at.timestamp()):
        # one sample a second: thousands of ticks in a news spike must not redefine the "usual" spread
        plans.spread_second[symbol] = int(at.timestamp())
        plans.spreads.add(symbol, ask - bid)
    plans.mids[symbol] = float((bid + ask) / 2)
    with contextlib.suppress(Exception):
        plans.news.on_quote(symbol, bid, ask, at)


async def stop_warnings(plans: PlanService, symbol: str) -> list[str]:
    """After a shock: open trades on this market whose stop is within 2 spreads of the price can be jumped."""
    out = []
    for paper in (True, False):
        try:
            conn, _ = plans.conn(paper)
            q = await conn.quote(symbol)
            positions = [p for p in await conn.positions() if p.symbol == symbol and p.stop_loss is not None]
        except Exception:
            continue
        for p in positions:
            assert p.stop_loss is not None
            px = q.bid if p.side is Side.BUY else q.ask
            if abs(px - p.stop_loss) < 2 * q.spread:
                out.append(f"Your stop on {symbol} at {p.stop_loss} is within 2 spreads ({q.spread}) of the price: "
                           "in a fast market it can be filled well past that level.")  # fmt: skip
    return out


async def reduce_intraday(plans: PlanService, symbol: str) -> None:
    """Option (off by default): halve trades on this market opened in the last 24 hours."""
    now = plans.clock()
    for paper in (True, False):
        try:
            conn, _ = plans.conn(paper)
            positions = await conn.positions()
        except Exception:
            continue
        for p in positions:
            if p.symbol != symbol or now - p.open_time > timedelta(hours=24):
                continue
            half = (p.lots / 2).quantize(Decimal("0.01"))
            if half > 0:
                await plans.engine.apply(Action("partial_close", p.id, lots=half, reason="breaking news (setting)"),
                                         paper=paper)  # fmt: skip


async def news_loop(
    plans: PlanService, every: float = 30.0, clock: Callable[[], datetime] | None = None
) -> None:
    """Background: poll headline sources, fill the N5 log, refresh the calendar, re-read the lab's flags."""
    last_cal = datetime.min.replace(tzinfo=UTC)
    while True:
        now = (clock or plans.clock)()
        mon = plans.news
        if mon is not None:
            with contextlib.suppress(Exception):
                await mon.poll()
            with contextlib.suppress(Exception):
                mon.fill_returns()
            if mon.risk is not None:
                with contextlib.suppress(Exception):
                    mon.risk.event_sensitive = event_sensitive_strategies(plans.lab().approvals())
        if plans.calendar is not None and now - last_cal >= CALENDAR_EVERY:
            last_cal = now
            with contextlib.suppress(Exception):
                err = await plans.calendar.refresh()
                if err:
                    log.warning("calendar: %s", err)
        await asyncio.sleep(every)
