"""Glue between the API and the engine for the companion panel (T29): runs the Trade Planner on live data, sends a
plan through the execution engine, and builds the watchlist, positions-with-P&L and mini-bar summaries."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from app.analysis.chart_reading import Analysis, analyze
from app.analysis.chart_reading import Settings as ChartSettings
from app.analysis.mtf import STACKS, TF_WORDS, Layer, MTFContext, stack_for
from app.analysis.mtf import build as build_mtf
from app.bridges.mt5_panel import Test, saved_tests
from app.bridges.overlay import OverlayWriter, payload
from app.coach.recovery import LOOKBACK_DAYS, Recovery, recovery
from app.connectors.base import Connector
from app.connectors.errors import ConnectorError, MarketClosed
from app.connectors.paper import LivePaperBroker
from app.copytrade.copier import Copier, Copy, CopyError
from app.copytrade.importers import fingerprint
from app.copytrade.importers import load as load_history
from app.copytrade.intake import ConnectorSource, Source, SourceChanged
from app.copytrade.models import ImportProblem, TraderHistory
from app.copytrade.models import check as check_history
from app.copytrade.sizing import CopySettings
from app.copytrade.store import TraderStore
from app.data.frames import bars_to_frame
from app.data.live import SpreadTracker
from app.domain import (
    AutonomyLevel,
    Direction,
    Quote,
    Side,
    SymbolSpec,
    Timeframe,
    TradePlanRequest,
    canonical_symbol,
)
from app.domain.risk import HARD_MAX_RISK_PER_TRADE
from app.domain.sizing import price_pnl
from app.execution import ExecutionEngine, ManagedOrder, OrderState
from app.journal.replay import replay_skipped
from app.journal.trades import SignalRecord
from app.lab.registry import LabRegistry
from app.news.calendar import Calendar
from app.news.events import EconomicEvent, Impact
from app.news.monitor import NewsMonitor
from app.planner.fill import PlanContext, StrategyHint, timeframe_for
from app.planner.goal import TradeSource, UserGoal, plan_goal
from app.planner.planner import Planner, TradePlan, Verdict, confirmation_text, stale_reason
from app.predict.metalabel import MetaModel, train
from app.predict.ranges import price_range
from app.predict.service import ModelStore, card_text, decide, estimate
from app.risk import TradeRequest
from app.strategies import Features, Recommendation, Signal, Strategy, compile_plan, evaluate, latest
from app.strategies.ensemble import combine
from app.strategies.status import Status

log = logging.getLogger("app.plans")

PLAN_BARS = 1500
TREND_BARS = 400
MTF_BARS = 600  # bars fetched for each higher layer of a multi-timeframe stack
MARKET_TTL = timedelta(minutes=5)  # how long a watchlist market sentence is reused


class PlanError(Exception):
    pass


@dataclass
class MarketRead:
    chart: Analysis
    mtf: MTFContext
    signals: list[Signal]
    rec: Recommendation
    range: Any = None  # T27 PriceRange: the 80% range for the next 5 bars


# How much history a backtest uses by default: enough trades on slow timeframes, bounded run time on fast ones.
BACKTEST_YEARS = {Timeframe.D1: 8.0, Timeframe.H4: 4.0, Timeframe.H1: 2.0, Timeframe.M30: 1.0, Timeframe.M15: 0.5,
                  Timeframe.M5: 0.25, Timeframe.M1: 0.05}  # fmt: skip
VALIDATE_YEARS = {Timeframe.D1: 15.0, Timeframe.H4: 6.0, Timeframe.H1: 3.0, Timeframe.M30: 2.0, Timeframe.M15: 1.0,
                  Timeframe.M5: 0.5, Timeframe.M1: 0.1}  # fmt: skip


def bar_id(now: datetime, tf: Timeframe) -> int:
    """Which candle we are in. Cached analysis is dropped when this changes, so a candle that has just closed is
    read within seconds. Two seconds' grace lets the candle's last ticks arrive first."""
    return int(now.timestamp() - 2) // tf.seconds


def pick(view: dict[str, Any], quote: Quote, tests: list[Test], symbol: str, tf: Timeframe) -> tuple[dict[str, Any] | None, str]:  # fmt: skip
    """The best setup that can be entered now: a good saved test first, then its average result, then how well the
    setup fits its rules. Without one: why not."""
    if view["verdict"] == "no_trade":
        return None, f"No good trade now: {view['reason'].rstrip('.')}"
    known = {t.strategy: t for t in tests if t.symbol == canonical_symbol(symbol) and t.timeframe == tf.value}
    found: list[tuple[tuple[bool, float, float], dict[str, Any]]] = []
    against = ""
    for s in view["signals"]:
        sign, price = (1, float(quote.ask)) if s["side"] == "buy" else (-1, float(quote.bid))
        target = s["targets"][0] if s["targets"] else None
        why = s["skipped"]
        if not why and s["side"] != view["side"]:
            why = "other strategies point the other way"
        if not why and (s["stop"] is None or s["order_type"] != "market"):
            why = "its entry price has not been reached"
        if not why and (
            (price - s["stop"]) * sign <= 0 or (target is not None and (target - price) * sign <= 0)
        ):
            why = "the price has already passed its stop or target"
        if why:
            against = against or f"{s['name']} says {s['side']}, but it was not picked ({why.rstrip('.')})"
            continue
        t = known.get(s["id"])
        found.append(((t is not None and t.good, t.each if t else 0.0, s["confidence"]), s | {"test": t}))
    if not found:
        none = f"no strategy has a setup on {TF_WORDS[tf]} candles, which fit your time limit"
        return None, f"No good trade now: {against or none}"
    return max(found, key=lambda x: x[0])[1], ""


def regime_names(x: Layer) -> list[str]:
    """What a strategy's ``suitable_regimes`` may call this layer: "trend_up" is also a "trend"."""
    names = [
        x.label,
        *(["trend"] if x.label.startswith("trend_") else []),
        *(["volatile_trend"] * x.volatile_trend),
    ]
    return [] if x.label == "no_data" else names


@dataclass
class PlanService:
    engine: ExecutionEngine
    planner: Planner
    calendar: Calendar | None = None
    overlay: OverlayWriter | None = None
    watchlist: list[str] = field(default_factory=lambda: ["XAUUSD", "EURUSD", "GBPUSD", "US30", "BTCUSD"])
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    plans: dict[str, TradePlan] = field(default_factory=dict)
    _plan_paper: dict[str, bool] = field(default_factory=dict)
    _market: dict[str, tuple[datetime, MTFContext]] = field(default_factory=dict)
    spread_second: dict[str, int] = field(
        default_factory=dict
    )  # last second a spread was sampled, per symbol
    _lab: LabRegistry | None = None
    _models: ModelStore | None = None
    _goals: dict[Any, dict[str, Any]] = field(default_factory=dict)
    copy_from: Source | None = None  # whom to copy; None: the account open in MetaTrader 5 (T19)
    _copier: Copier | None = None
    user_plan: dict[str, Any] = field(default_factory=dict)  # the user's own trading plan (T12); {} = none
    news: NewsMonitor | None = None  # T08 parts B–E: headlines, shocks, the news gate (newsfeed.attach_news)
    spreads: SpreadTracker | None = None
    mids: dict[str, float] = field(default_factory=dict)  # latest mid price per broker symbol
    _names: dict[str, str] = field(default_factory=dict)  # watchlist name → broker name, once resolved

    # ------------------------------------------------------------ helpers

    def conn(self, paper: bool | None = None) -> tuple[Connector, bool]:
        if paper is None:
            paper = self.engine.live is None or self.engine.permissions.effective(None) is AutonomyLevel.PAPER
        if paper:
            return self.engine.paper, True
        assert self.engine.live is not None
        return self.engine.live, False

    async def resolve(self, conn: Connector, symbol: str) -> str:
        """Accept 'XAUUSD' when the broker calls it 'XAUUSD.m' (suffix handling)."""
        specs = await conn.list_symbols()
        names = [s.symbol for s in specs]
        if symbol in names:
            spec = specs[names.index(symbol)]
            if spec.tradable:
                return symbol
            # HFM lists EURUSD but only takes trades on EURUSD.Z
            for s in specs:
                if s.tradable and s.canonical == spec.canonical and s.asset_class is spec.asset_class:
                    self._names[symbol] = s.symbol
                    return s.symbol
            return symbol
        specs = sorted(specs, key=lambda s: not s.tradable)  # stable: tradable names first
        names = [s.symbol for s in specs]
        base = symbol.upper().replace("/", "")
        for n in names:
            if n.upper().replace("/", "").startswith(base):
                self._names[symbol] = n
                return n
        want = canonical_symbol(symbol)  # another name for the same market: HFM calls US30 "USA30"
        for s in specs:
            if s.canonical == want:
                self._names[symbol] = s.symbol
                return s.symbol
        raise PlanError(f"{symbol} is not available on this account")

    def watch_symbols(self) -> list[str]:
        """The watchlist in the broker's own names where known (news monitor, alerts)."""
        return [self._names.get(w, w) for w in self.watchlist]

    def mid_price(self, symbol: str) -> float | None:
        if symbol in self.mids:
            return self.mids[symbol]
        c = canonical_symbol(symbol)
        return next((v for k, v in self.mids.items() if canonical_symbol(k) == c), None)

    def news_block(self, symbol: str, strategy_id: str | None = None) -> str | None:
        """Why new entries on this market are paused right now (calendar window, event-sensitive strategy,
        shock or breaking news, fail-closed calendar), or None. Spread is checked when the order is sent."""
        gate = self.engine.risk.news
        if gate is None:
            return None
        blk = gate.is_blocked(symbol, self.clock(), strategy_id=strategy_id)
        return blk.reason if blk.blocked else None

    def calendar_warning(self) -> str | None:
        gate = self.engine.risk.news
        warn = getattr(gate, "calendar_warning", None)
        return warn() if callable(warn) else None

    def news_skip(self, s: dict[str, Any], symbol: str) -> None:
        """Mark one idea the news gate would refuse now ("Skipped: US CPI in 20 min"); the odds-check reason
        comes back when the pause ends."""
        s.setdefault("odds_skipped", s.get("skipped"))
        why = self.news_block(symbol, s.get("id"))
        if why and not why.startswith(("Skipped", "Paused")):
            why = f"Skipped: {why}"
        s["skipped"], s["news"] = (why, True) if why else (s["odds_skipped"], False)

    def _news_skips(self, symbol: str, view: dict[str, Any]) -> dict[str, Any]:
        for s in view.get("signals", []):
            self.news_skip(s, symbol)
        return view

    async def frames(
        self,
        conn: Connector,
        symbol: str,
        tfs: tuple[Timeframe, ...],
        now: datetime,
        have: dict[Timeframe, Any],
    ) -> dict[Timeframe, Any]:
        """Bars for every layer of a stack (reusing frames already fetched)."""
        out = dict(have)
        for tf in tfs:
            if tf not in out:
                bars = await conn.get_bars(symbol, tf, now - tf.delta * MTF_BARS * 2 - timedelta(days=7), now)
                out[tf] = bars_to_frame(bars) if bars else None
        return {k: v for k, v in out.items() if v is not None and k in tfs}

    async def market(self, conn: Connector, symbol: str, digits: int, asset_class: str) -> MTFContext:
        """Multi-timeframe read of one market on the default swing stack (daily / 4-hour / 1-hour), cached."""
        now = self.clock()
        hit = self._market.get(symbol)
        if (
            hit is not None
            and now - hit[0] < MARKET_TTL
            and bar_id(hit[0], Timeframe.H1) == bar_id(now, Timeframe.H1)
        ):
            return hit[1]
        fr = await self.frames(conn, symbol, STACKS["swing"], now, {})
        ctx = await asyncio.to_thread(build_mtf, symbol, fr, "swing", digits=digits, asset_class=asset_class)
        self._market[symbol] = (now, ctx)
        return ctx

    def read(self, spec: Any, tf: Timeframe, bars: Any, layers: dict[Timeframe, Any],
             events: list[EconomicEvent]) -> MarketRead:  # fmt: skip
        """Chart reading (T10), multi-timeframe context (T11) and the strategy library (T12) on one bar series."""
        ac = spec.asset_class.value
        chart = analyze(bars, digits=spec.digits, settings=ChartSettings(asset_class=ac))
        mtf = build_mtf(spec.symbol, layers, stack_for(tf), digits=spec.digits, asset_class=ac)
        swap = (float(spec.swap_long), float(spec.swap_short)) if spec.swap_mode.value != "none" else None
        feats = Features(spec.symbol, tf.value, bars, digits=spec.digits, asset_class=ac, events=events,
                         higher={k: v for k, v in layers.items() if k is not tf}, swap=swap)  # fmt: skip
        feats.__dict__["analysis"] = chart  # same bars and settings: reuse the chart reading
        sigs, rec = evaluate(feats, within=2, swap=swap)
        sigs, rec = self.probabilities(feats, spec, sigs, rec)
        if self.user_plan:  # shown next to the library, without a vote in its overall view
            try:
                sigs = sigs + latest(compile_plan(self.user_plan), feats, within=2)
            except Exception:  # a plan that cannot be read must not take the market view down
                log.exception("the user's trading plan failed on %s %s", spec.symbol, tf.value)
        rng = None
        with contextlib.suppress(ValueError, KeyError, IndexError, FloatingPointError):
            rng = price_range(bars, horizon=5, level=0.8)
            rng.digits = spec.digits
        return MarketRead(chart, mtf, sigs, rec, rng)

    @property
    def models(self) -> ModelStore:
        if self._models is None:
            self._models = ModelStore(self.engine.data_dir / "models")
        return self._models

    def probabilities(self, f: Features, spec: Any, sigs: list[Signal],
                      rec: Recommendation, *, journal: bool = True) -> tuple[list[Signal], Recommendation]:  # fmt: skip
        """T27: attach P(win) to each idea; skip ideas whose cautious estimate is below breakeven after costs
        (they stay in the journal with the reason, unless ``journal`` is off) and re-weigh the rest."""
        from app.strategies import REGISTRY

        out: list[Signal] = []
        for s in sigs:
            cls = REGISTRY.get(s.strategy_id)
            if s.kind != "entry" or s.stop is None or cls is None:
                out.append(s)
                continue
            try:
                p, _ = estimate(cls(), f, s, spec, self.models)
            except (ValueError, IndexError, KeyError):
                out.append(s)
                continue
            ok, why = decide(p)
            out.append(s.model_copy(update={"p_win": p, "skip_reason": why}))
            if not ok and journal and self.engine.journal is not None and s.time is not None:
                self.engine.journal.record_signal(SignalRecord(
                    id=f"{s.strategy_id}:{f.symbol}:{s.time.isoformat()}", at=s.time, symbol=f.symbol,
                    side=Side(s.side), strategy=s.strategy_id, taken=False, reasons=[why],
                    entry=Decimal(repr(s.entry)), stop=Decimal(repr(s.stop)),
                    target=Decimal(repr(s.targets[0])) if s.targets else None))  # fmt: skip
        if any(s.skip_reason for s in out):
            rec = combine([s for s in out if not s.skip_reason])
        best = max((s for s in out if s.p_win is not None and not s.skip_reason and s.side == rec.side),
                   key=lambda s: s.confidence, default=None)  # fmt: skip
        if best is not None and best.p_win is not None:
            rec = rec.model_copy(update={"p_win": round(best.p_win.point, 3)})
        return out, rec

    async def analysis(
        self, symbol: str, tf: Timeframe = Timeframe.H1, paper: bool | None = None
    ) -> dict[str, Any]:
        """``GET /v1/analysis/{symbol}``: what the bot reads on a market right now, without planning a trade."""
        conn, _ = self.conn(paper)
        symbol = await self.resolve(conn, symbol)
        spec = next(s for s in await conn.list_symbols() if s.symbol == symbol)
        now = self.clock()
        bars = await conn.get_bars(symbol, tf, now - tf.delta * PLAN_BARS * 2 - timedelta(days=7), now)
        bars = [b for b in bars if b.complete][-PLAN_BARS:]
        if len(bars) < 300:
            raise PlanError(f"Not enough price history for {symbol} yet ({len(bars)} bars)")
        frame = bars_to_frame(bars)
        layers = await self.frames(conn, symbol, STACKS[stack_for(tf)], now, {tf: frame})
        cal = self.calendar
        events = cal.for_symbol(symbol, now - timedelta(days=2), now + timedelta(days=1)) if cal else []
        rd = await asyncio.to_thread(self.read, spec, tf, frame, layers, events)
        return {"symbol": symbol, "timeframe": tf.value, "market": rd.mtf.summary(), "tradeable": rd.mtf.tradeable,
                "levels": rd.mtf.levels_text(), "chart": rd.chart.summary(),
                "regimes": {x.timeframe.value: regime_names(x) for x in rd.mtf.layers},
                "strategies": self._news_skips(symbol, self.strategy_view(rd.signals, rd.rec, rd.range))}  # fmt: skip

    async def replay_skipped(self) -> int:
        """T20: find out what the ideas the bot skipped would have done, for the weekly review."""
        if self.engine.journal is None:
            return 0
        conn, _ = self.conn()

        async def bars(symbol: str, start: datetime, end: datetime) -> list[Any]:
            found = await conn.get_bars(await self.resolve(conn, symbol), Timeframe.M15, start, end)
            return [b for b in found if b.complete]

        return await replay_skipped(self.engine.journal, bars, self.clock())

    # ------------------------------------------------------------ backtests (T13)

    async def backtest(self, strategy_id: str, symbols: list[str], tf: Timeframe = Timeframe.D1,
                       years: float | None = None, balance: Decimal | None = None) -> dict[str, Any]:  # fmt: skip
        """Run a strategy over this account's own history with its contract specs and the user's risk rules.
        Read-only: history and specs only. The report is saved under the data folder."""
        from app.lab.backtest.suite import backtest
        from app.lab.report import save, summary

        cls = self._testable(strategy_id)
        markets, cfg = await self._history(symbols, tf, years or BACKTEST_YEARS.get(tf, 1.0), balance)
        registry = self.lab()
        _, doc = await asyncio.to_thread(backtest, cls(), markets, cfg, registry=registry, source="panel")
        _, page = save(doc, self.engine.data_dir / "backtests")
        return summary(doc) | {"report": str(page)}

    def _testable(self, strategy_id: str) -> type[Strategy]:
        from app.strategies import REGISTRY

        cls = REGISTRY.get(strategy_id)
        if cls is None or cls.kind == "filter":
            raise PlanError(f"{strategy_id} is not a strategy that can be backtested")
        return cls

    async def _history(self, symbols: list[str], tf: Timeframe, years: float, balance: Decimal | None,
                       *, skip_missing: bool = False) -> tuple[list[Any], Any]:  # fmt: skip
        """This account's own history and contract specs (read-only), plus the backtest settings."""
        from app.data.frames import bars_to_frame
        from app.lab.backtest.engine import BacktestConfig, Market
        from app.lab.backtest.fx import fetch_rates

        conn = self.engine.live or self.engine.paper
        now = self.clock()
        trade_from = now - timedelta(days=365 * years)
        load_from = trade_from - max(tf.delta * 400, timedelta(days=30))  # indicator warm-up
        specs = {s.symbol: s for s in await conn.list_symbols()}
        markets = []
        for want in symbols:
            try:
                name = await self.resolve(conn, want)
                bars = [b for b in await conn.get_bars(name, tf, load_from, now) if b.complete]
                if name not in specs:
                    raise PlanError(f"{want} is not offered by this account")
                if len(bars) < 300:
                    raise PlanError(
                        f"Not enough price history for {name} on {tf.value} yet ({len(bars)} bars)"
                    )
            except (PlanError, ConnectorError):
                if skip_missing:
                    continue
                raise
            cal = self.calendar
            events = cal.for_symbol(name, load_from, now) if cal else []
            df = bars_to_frame(bars)
            df.attrs["instrument"] = name
            markets.append(Market(specs[name], df, events))
        acct = await conn.account()
        ready = []
        for mk in markets:  # markets priced in another currency also need that currency's history
            try:
                ready += await fetch_rates([mk], list(specs.values()),
                                           lambda s: conn.get_bars(s, tf, load_from, now), tf, acct.currency)  # fmt: skip
            except (ValueError, ConnectorError) as e:
                if not skip_missing:
                    raise PlanError(str(e)) from e
        markets = ready
        cfg = BacktestConfig(tf, start_balance=balance or acct.balance, currency=acct.currency, trade_from=trade_from,
                             risk=self.engine.risk.settings)  # fmt: skip
        return markets, cfg

    def lab(self) -> LabRegistry:
        """The trial registry, holdouts and approvals (``lab.db`` in the data folder)."""
        if self._lab is None:
            self._lab = LabRegistry(self.engine.data_dir / "lab.db")
        return self._lab

    async def validate(self, strategy_id: str, symbols: list[str], tf: Timeframe = Timeframe.D1,
                       years: float | None = None) -> dict[str, Any]:  # fmt: skip
        """The T14 validation lab on this account's history (read-only). Records the approval; only a strategy that
        passes everything, paper trading included, may trade live (within the user's autonomy settings)."""
        from app.domain.symbols import canonical_symbol
        from app.lab import validation as v

        cls = self._testable(strategy_id)
        years = years or VALIDATE_YEARS.get(tf, 1.0)
        markets, cfg = await self._history(symbols, tf, years, None)
        names = v.related_symbols([m.spec.canonical for m in markets])
        related, _ = await self._history(names, tf, years, None, skip_missing=True) if names else ([], None)
        want = {m.spec.canonical for m in markets}
        journal = self.engine.journal
        paper = [v.PaperTrade(t.closed_at, float(t.net), float(t.planned_risk) if t.planned_risk else None)
                 for t in (journal.trades() if journal is not None else [])
                 if t.strategy == strategy_id and t.tags.get("venue") == "paper"
                 and canonical_symbol(t.symbol) in want]  # fmt: skip
        cfg = replace(cfg, trade_from=None)  # validation uses all history after the warm-up
        try:
            doc = await asyncio.to_thread(v.validate, cls(), markets, cfg, registry=self.lab(), related=related,
                                          paper=paper, status=self.engine.strategy_status)  # fmt: skip
        except ValueError as e:
            raise PlanError(str(e)) from e
        v.save(doc, self.engine.data_dir / "validations")
        return v.summary(doc)

    def approvals(self) -> list[dict[str, Any]]:
        """Every validation outcome, newest first (without the trade-by-trade numbers)."""
        out = []
        for a in self.lab().approvals():
            d = a.to_dict()
            d["metrics"] = {k: val for k, val in d["metrics"].items() if k != "oos_r"}
            out.append(d)
        return out

    async def goal(self, goal: UserGoal) -> dict[str, Any]:
        """T15: Monte Carlo goal planner over the strategies' latest out-of-sample trades from the validation lab.
        Cached by (validation records, inputs). Read-only: nothing is traded."""
        approvals = []
        for sid in goal.strategies:
            found = self.lab().approvals(sid)
            if not found:
                raise PlanError(
                    f"{sid} has not been through the validation lab yet: run 'Check for approval' first"
                )
            approvals.append(found[0])
        s = self.engine.risk.settings
        goal = goal.model_copy(update={"current_risk": min(float(s.risk_per_trade), 0.02),
                                       "risk_cap": min(goal.risk_cap, float(HARD_MAX_RISK_PER_TRADE))})  # fmt: skip
        key = (tuple((a.key, a.validated_at.isoformat()) for a in approvals), goal.model_dump_json())
        if key in self._goals:
            return self._goals[key]
        currency = ""
        with contextlib.suppress(ConnectorError, OSError, RuntimeError, ValueError):
            conn, _ = self.conn()
            currency = (await conn.account()).currency
        try:
            src = TradeSource.from_approvals(approvals)
        except ValueError as e:
            raise PlanError(str(e)) from e
        out = await asyncio.to_thread(plan_goal, goal, src, currency=currency)
        if len(self._goals) >= 32:
            self._goals.pop(next(iter(self._goals)))
        self._goals[key] = out
        return out

    async def train_model(self, strategy_id: str, symbols: list[str], timeframes: list[Timeframe],
                          years: float | None = None) -> dict[str, Any]:  # fmt: skip
        """T27: label every past idea of a strategy on these markets and timeframes (pooled), fit and judge the
        meta-label model, save it. It is only used if it beats the plain win rate out of sample. Read-only."""
        from app.predict.service import dataset

        cls = self._testable(strategy_id)
        pairs = []
        for tf in timeframes:
            markets, _ = await self._history(
                symbols, tf, years or VALIDATE_YEARS.get(tf, 1.0), None, skip_missing=True
            )
            pairs += [(m, tf) for m in markets]
        if not pairs:
            raise PlanError("No price history for those markets")

        def work() -> MetaModel:
            events, X = dataset(cls(), pairs)
            return train(events, X, registry=self.lab(), strategy=strategy_id)

        model = await asyncio.to_thread(work)
        self.models.save(model)
        return self._model_view(model)

    def _model_view(self, m: MetaModel) -> dict[str, Any]:
        rep = {k: v for k, v in m.report.items()}
        return {"strategy": m.strategy, "enabled": m.enabled, "active": m.active, "demoted": m.demoted,
                "reason": m.reason, "events": m.n, "win_rate": m.wins / m.n if m.n else None,
                "breakeven": m.breakeven, "trained_at": m.trained_at.isoformat(), "report": rep,
                "live": self._live_reliability(m).to_dict()}  # fmt: skip

    def _live_reliability(self, m: MetaModel) -> Any:
        from app.predict import monitor

        journal = self.engine.journal
        trades = [t for t in (journal.trades(start=m.trained_at) if journal is not None else [])
                  if (t.tags.get("p_win_by") or t.strategy) == m.strategy and t.predicted_p_win is not None]  # fmt: skip
        return monitor.check([float(t.predicted_p_win or 0) for t in trades], [t.net > 0 for t in trades])

    def models_view(self) -> list[dict[str, Any]]:
        """Every saved model with its out-of-sample report and live reliability. A model whose live hit rate
        drifts more than 2 standard errors from what it said (50+ trades) is demoted to the base rate."""
        out = []
        for m in self.models.all():
            live = self._live_reliability(m)
            if live.demote and not m.demoted:
                m.demoted = True
                m.reason = f"Demoted to the plain win rate: {live.text()}."
                self.models.save(m)
            out.append(self._model_view(m))
        return out

    def monitor_approvals(self) -> list[tuple[str, str]]:
        """Send approved strategies whose live results left the backtest's range back to paper (T14)."""
        from app.lab.monitor import ApprovalMonitor

        store, journal = self.engine.strategy_status, self.engine.journal
        if store is None or journal is None:
            return []
        return ApprovalMonitor(self.lab(), store, journal).check(self.clock())

    # ------------------------------------------------------------ copy trading (T18)

    def traders(self) -> TraderStore:
        return TraderStore(self.engine.data_dir / "copy")

    async def add_trader(self, name: str, *, data: bytes | None = None, start_balance: float | None = None,
                         screened: int = 1) -> dict[str, Any]:  # fmt: skip
        """Judge a trader from a file they shared, or (``data`` None) from the account open in MetaTrader 5.
        Read-only: nothing is copied."""
        from app.copytrade.analysis import analyse

        try:
            if data is not None:
                h = await asyncio.to_thread(load_history, data, start_balance)
            else:
                src = self.copy_source()
                found = await src.record() if src is not None else None
                if found is None:
                    raise PlanError(
                        "No MetaTrader 5 account is connected. Open MetaTrader 5, or import a file."
                    )
                h = check_history(found, start_balance)
        except (ImportProblem, ConnectorError) as e:
            raise PlanError(str(e)) from e
        known = {c["id"] for c in self.traders().cards()} | {fingerprint(h)}
        bars = await self._trader_bars(h)
        card = await asyncio.to_thread(analyse, h, bars, screened=max(screened, len(known)), now=self.clock())
        return self.traders().save(name, h, card)

    # ------------------------------------------------------------ copier (T19): paper account only

    def copy_source(self) -> Source | None:
        live = self.engine.live
        if self.copy_from is None and live is not None:
            self.copy_from = ConnectorSource(live)
        return self.copy_from

    def copier(self) -> Copier:
        if self._copier is None:
            folder = self.engine.data_dir / "copying"
            self._copier = Copier(self.engine, folder, self.copy_source, self._trader_bars)
        return self._copier

    async def start_copy(self, name: str, settings: CopySettings, *, screened: int = 1,
                         accept_unproven: bool = False) -> Copy:  # fmt: skip
        """Checks the account open in MetaTrader 5 again (T18), then follows it in the paper account."""
        src = self.copy_source()
        try:
            if src is None:
                raise CopyError("No MetaTrader 5 account is connected, so there is nobody to follow.")
            account = (await src.read()).ref
            card = await self.add_trader(name, screened=screened)
            return await self.copier().start(card, settings, accept_unproven=accept_unproven, account=account)
        except (CopyError, ConnectorError, SourceChanged) as e:
            raise PlanError(str(e)) from e

    async def _trader_bars(self, h: TraderHistory) -> dict[str, tuple[Any, int]]:
        """Candles for the trader's markets from the connected platform, to price their open trades. Best effort:
        a market it does not have is reported on the card."""
        conn, _ = self.conn()
        start = min(t.opened for t in h.trades) - timedelta(days=5)
        end = max(t.closed or self.clock() for t in h.trades) + timedelta(days=1)
        tf = Timeframe.H1 if (end - start).days <= 3 * 366 else Timeframe.H4
        out: dict[str, tuple[Any, int]] = {}
        for s in {t.symbol for t in h.trades}:
            with contextlib.suppress(ConnectorError, PlanError, OSError, RuntimeError, ValueError, KeyError):
                name = await self.resolve(conn, canonical_symbol(s))
                bars = [b for b in await conn.get_bars(name, tf, start, min(end, self.clock())) if b.complete]
                if bars:
                    out[s] = (bars_to_frame(bars), int(tf.delta.total_seconds()))
        return out

    def backtests(self, limit: int = 20) -> list[dict[str, Any]]:
        """Saved backtest summaries, newest first."""
        import json

        from app.lab.report import summary

        folder = self.engine.data_dir / "backtests"
        files = (
            sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
            if folder.exists()
            else []
        )
        out = []
        for f in files:
            try:
                out.append(
                    summary(json.loads(f.read_text(encoding="utf-8")))
                    | {"report": str(f.with_suffix(".html"))}
                )
            except (OSError, ValueError, KeyError):
                continue
        return out

    def strategy_view(self, sigs: list[Signal], rec: Recommendation, rng: Any = None) -> dict[str, Any]:
        """What the panel shows about the strategy library for one plan: each idea with its honest chance (T27,
        a band, how many past setups, breakeven and method) and the expected price range. Never a direction
        forecast."""
        store = self.engine.strategy_status

        def status(sid: str) -> str:
            return (store.get(sid) if store is not None else Status.PAPER).value

        def prob(s: Signal) -> dict[str, Any] | None:
            p = s.p_win
            if p is None:
                return None
            return p.model_dump() | {"band": p.band(), "text": card_text(p)}

        return {
            "verdict": rec.verdict, "side": rec.side, "confidence": rec.confidence, "p_win": rec.p_win,
            "reason": rec.reason,
            "signals": [{"id": s.strategy_id, "name": s.strategy_name, "side": s.side, "grade": s.grade,
                         "confidence": s.confidence, "rationale": s.rationale, "entry": s.entry,
                         "order_type": s.order_type, "stop": s.stop, "targets": s.targets,
                         "exit_plan": s.exit_plan, "status": status(s.strategy_id), "p_win": prob(s),
                         "skipped": s.skip_reason or None}
                        for s in sorted(sigs, key=lambda x: -x.confidence)],
            "range": (rng.to_dict() | {"text": rng.text()}) if rng is not None and math.isfinite(rng.low) else None,
        }  # fmt: skip

    def next_event(self, symbol: str, high_only: bool = False) -> EconomicEvent | None:
        if self.calendar is None:
            return None
        evs = self.calendar.upcoming(symbol, days=7)
        if high_only:
            evs = [e for e in evs if e.impact is Impact.HIGH]
        return min(evs, key=lambda e: e.time_utc, default=None)

    # ------------------------------------------------------------ planning

    def recovery_advice(self, venue: str) -> Recovery | None:
        """Suggested half risk after a losing run on this account (advice only: nothing is changed or blocked)."""
        if self.engine.journal is None:
            return None
        trades = self.engine.journal.trades(self.clock() - timedelta(days=LOOKBACK_DAYS))
        return recovery([t for t in trades if t.tags.get("venue", "paper") == venue],
                        self.engine.risk.settings.risk_per_trade)  # fmt: skip

    async def plan(self, req: TradePlanRequest, paper: bool | None = None) -> dict[str, Any]:
        conn, is_paper = self.conn(paper)
        symbol = await self.resolve(conn, req.symbol)
        req = req.model_copy(update={"symbol": symbol})
        practice = self.engine.paper  # its quotes also give the currency rates that size trades at the broker
        if isinstance(practice, LivePaperBroker) and (conn is practice or symbol not in practice.tracked):
            practice.track(symbol)
            await practice.refresh()
        spec = next(s for s in await conn.list_symbols() if s.symbol == symbol)
        now = self.clock()
        tf = timeframe_for(req.time_limit)
        quote, account = await asyncio.gather(conn.quote(symbol), conn.account())
        bars = await conn.get_bars(symbol, tf, now - tf.delta * PLAN_BARS * 2 - timedelta(days=7), now)
        bars = [b for b in bars if b.complete][-PLAN_BARS:]
        if len(bars) < 300:
            raise PlanError(f"Not enough price history for {symbol} yet ({len(bars)} bars)")
        higher = await conn.get_bars(symbol, Timeframe.D1, now - timedelta(days=TREND_BARS * 2), now)
        events = self.calendar.for_symbol(symbol, now, now + req.time_limit) if self.calendar else []
        ctx = PlanContext(spec=spec, quote=quote, account=account, bars=bars_to_frame(bars), now=now, events=events, fx=self.engine.risk.fx)  # fmt: skip
        stack = stack_for(tf)
        have = {tf: ctx.bars} | ({Timeframe.D1: bars_to_frame(higher)} if higher else {})
        layers = await self.frames(conn, symbol, STACKS[stack], now, have)

        past = self.calendar.for_symbol(symbol, now - timedelta(days=2), now) if self.calendar else []

        # CPU-heavy: keep the API responsive
        rd = await asyncio.to_thread(self.read, spec, tf, ctx.bars, layers, [*past, *events])
        view = self._news_skips(symbol, self.strategy_view(rd.signals, rd.rec, rd.range))
        if req.direction is Direction.AUTO:
            tests = await asyncio.to_thread(saved_tests, self.engine.data_dir / "backtests")
            best, ctx.no_setup = pick(view, quote, tests, symbol, tf)
            if best is not None:
                t, store = best["test"], self.engine.strategy_status
                proven = (
                    t is not None and t.good and store is not None and store.live_allowed(best["id"], symbol)
                )
                ctx.strategy = StrategyHint(best["id"], Side(best["side"]), proven, best["name"])
                levels = {"stop": Decimal(repr(best["stop"])),
                          "target": Decimal(repr(best["targets"][0])) if best["targets"] else None}  # fmt: skip
                req = req.model_copy(update={k: v for k, v in levels.items() if getattr(req, k) is None})
                record = (
                    f"Past test: {t.text()}." if t else "It has no saved test on this market and candle size."
                )
                view["picked"] = {"id": best["id"], "name": best["name"], "why": best["rationale"], "proven": proven,
                                  "test": record + ("" if proven else " Not proven to make money.")}  # fmt: skip
        plan = await asyncio.to_thread(self.planner.plan, req, ctx)
        chart, mtf = rd.chart, rd.mtf
        warn = list(plan.warnings)
        if rd.rec.verdict == "trade" and plan.intent is not None and rd.rec.side != plan.intent.side.value:
            warn.append(f"The strategy library leans the other way ({rd.rec.reason[:-1]}).")
        cal_warn = self.calendar_warning()
        if cal_warn and cal_warn not in warn:
            warn.append(cal_warn)
        plan = plan.model_copy(update={"chart": [*mtf.levels_text(), *chart.summary()], "market": mtf.summary(),
                                       "strategies": view,
                                       "warnings": warn})  # fmt: skip
        self.plans[plan.id] = plan
        self._plan_paper[plan.id] = is_paper
        if self.overlay is not None:
            self.overlay.write(
                payload(
                    symbol,
                    plan,
                    currency=account.currency,
                    now=now,
                    next_event=self.next_event(symbol),
                    zones=chart.overlay_zones(),
                )
            )
        advice = self.recovery_advice("paper" if is_paper else "live")
        half = None if advice is None else (req.capital * advice.advised).quantize(Decimal("0.01"))
        follow = advice is not None and half and (req.max_risk is None or req.max_risk > half)
        return plan.model_dump(mode="json") | {
            "recovery": advice.to_dict(account.currency) | {"max_risk": str(half)}
            if advice and follow
            else None,
            "confirmation": confirmation_text(plan, account.currency),
            "currency": account.currency,
            "venue": "paper" if is_paper else "live",
        }

    @staticmethod
    def _stated_p_win(plan: TradePlan) -> tuple[float | None, str | None]:
        """The strongest kept library idea on the plan's side, if any: its stated P(win) goes in the journal
        so the live reliability check can compare it with what happened."""
        side = plan.side.value if plan.side is not None else None
        ideas = [s for s in (plan.strategies or {}).get("signals", [])
                 if s.get("side") == side and s.get("p_win") and not s.get("skipped")]  # fmt: skip
        picked = (plan.strategies or {}).get("picked", {}).get("id")
        best = max(ideas, key=lambda s: (s["id"] == picked, s.get("confidence", 0)), default=None)
        return (float(best["p_win"]["point"]), str(best["id"])) if best else (None, None)

    async def send(self, plan_id: str, *, paper: bool, confirmed: bool) -> ManagedOrder:
        plan = self.plans.get(plan_id)
        if plan is None:
            raise PlanError("This plan is no longer available: simulate again")
        if plan.verdict is Verdict.BLOCKED or plan.side is None:
            raise PlanError("This plan breaks a risk rule and can't be sent")
        if not paper and not confirmed:
            raise PlanError("A real trade needs your confirmation of the risk")
        conn, _ = self.conn(paper)
        reason = stale_reason(plan, await conn.quote(plan.symbol), self.clock())
        if reason:
            raise PlanError(reason)
        p_win, p_by = self._stated_p_win(plan)
        req = TradeRequest(symbol=plan.symbol, side=plan.side, stop=plan.stop, target=plan.target, lots=plan.lots,
                           origin="planner", strategy_id=None, p_win=p_win, p_win_by=p_by,
                           p_target=plan.sim.p_target if plan.sim is not None else None)  # fmt: skip
        order = await self.engine.submit(req, planned_entry=plan.entry, force_paper=paper)
        if order.state is OrderState.AWAITING_APPROVAL and confirmed:
            order = await self.engine.approve(
                order.client_order_id
            )  # the confirmation dialog WAS the approval
        return order

    # ------------------------------------------------------------ panel data

    async def positions(self, paper: bool | None = None) -> list[dict[str, Any]]:
        conn, is_paper = self.conn(paper)
        account = await conn.account()
        specs = {s.symbol: s for s in await conn.list_symbols()}
        out = []
        for p in await conn.positions():
            q = await conn.quote(p.symbol)
            px = q.bid if p.side is Side.BUY else q.ask
            spec = specs.get(p.symbol)
            pnl = (
                price_pnl(spec, p.side, p.lots, p.open_price, px, account.currency, self.engine.risk.fx)
                if spec
                else None
            )
            to_stop = abs(px - p.stop_loss) if p.stop_loss is not None else None
            to_target = abs(p.take_profit - px) if p.take_profit is not None else None
            out.append(p.model_dump(mode="json") | {
                "price": str(px), "pnl": None if pnl is None else str(pnl + p.swap + p.commission),
                "to_stop": None if to_stop is None else str(to_stop),
                "to_target": None if to_target is None else str(to_target),
                "currency": account.currency, "venue": "paper" if is_paper else "live",
                "managed": any(o.client_order_id == p.client_order_id for o in self.engine.orders.values()),
            })  # fmt: skip
        return out

    async def watch(self, paper: bool | None = None) -> list[dict[str, Any]]:
        conn, _ = self.conn(paper)
        now = self.clock()
        rows = []
        specs = {s.symbol: s for s in await conn.list_symbols()}
        for want in self.watchlist:
            try:
                row = await self._watch_row(conn, await self.resolve(conn, want), specs, now)
            except (PlanError, ConnectorError):
                continue  # one market that gives no answer must not empty the whole list
            if row is not None:
                rows.append(row)
        return rows

    async def _watch_row(
        self, conn: Any, symbol: str, specs: dict[str, SymbolSpec], now: datetime
    ) -> dict[str, Any] | None:
        if isinstance(conn, LivePaperBroker):
            conn.track(symbol)
            await conn.refresh()
        try:
            q = await conn.quote(symbol)
        except MarketClosed:
            return None  # no price at all yet (market closed since the app started)
        d1 = await conn.get_bars(symbol, Timeframe.D1, now - timedelta(days=TREND_BARS * 2), now)
        spec = specs.get(symbol)
        digits = spec.digits if spec is not None else 5
        mkt = await self.market(conn, symbol, digits, spec.asset_class.value if spec is not None else "fx")
        top = mkt.layers[0]
        trend = {"trend_up": "up", "trend_down": "down"}.get(top.label, "none")
        change = None
        if d1:
            ref = d1[-1].open if not d1[-1].complete else d1[-1].close
            change = float((q.bid - ref) / ref * 100) if ref else None
        ev = self.next_event(symbol)
        return {"symbol": symbol, "bid": str(q.bid), "ask": str(q.ask), "change_pct": change,
                     "trend": trend, "market": mkt.summary(), "tradeable": mkt.tradeable,
                     "next_event": None if ev is None else {"title": ev.title, "time_utc": ev.time_utc.isoformat(),
                                                            "impact": ev.impact.value}}  # fmt: skip

    async def summary(self) -> dict[str, Any]:
        e = self.engine
        positions = await self.positions()
        pnl = sum((Decimal(p["pnl"]) for p in positions if p["pnl"] is not None), Decimal(0))
        nxt = None
        for sym in self.watchlist:
            try:
                ev = self.next_event(sym, high_only=True)
            except Exception:
                ev = None
            if ev and (nxt is None or ev.time_utc < nxt.time_utc):
                nxt = ev
        alerts = sum(1 for o in e.orders.values() if o.state is OrderState.UNKNOWN)
        alerts += 1 if e.permissions.state.auto_paused else 0
        alerts += 1 if e.risk.ledger.state.kill_switch else 0
        return {
            "connected": (e.live.connected if e.live else e.paper.connected),
            "venue": "live" if e.live is not None else "paper",
            "mode": e.permissions.effective(None).value,
            "open_pnl": str(pnl),
            "open_positions": len(positions),
            "currency": positions[0]["currency"] if positions else (await self.conn()[0].account()).currency,
            "next_event": None
            if nxt is None
            else {"title": nxt.title, "currency": nxt.currency, "time_utc": nxt.time_utc.isoformat()},
            "alerts": alerts,
            "kill_switch": e.risk.ledger.state.kill_switch,
            "awaiting_approval": sum(1 for o in e.orders.values() if o.state is OrderState.AWAITING_APPROVAL),
        }
