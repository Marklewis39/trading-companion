"""Event-driven backtester (T13): the live code path over history.

For every bar (all markets merged by time):

1. the next bar's open is shown to the paper broker (``PaperBroker.mark``);
2. decisions made on the bar that just closed are acted on at that open: strategy exits first, then entries go
   through the **live** :class:`~app.execution.ExecutionEngine` (risk manager, pre-send audit, paper fills);
3. the bar is fed to the broker, which handles pending orders, stops, targets (stop first when a bar touches both),
   swaps, funding and stop-out exactly as it does for the paper account;
4. the engine reconciles closed positions into the risk ledger (loss streaks, daily locks, drawdown halt).

Strategy signals come from the T12 runner, which only ever sees bars up to the decision bar. There is no
backtest-only fill logic: the only addition is "fill at the next open", which is how a closed-bar decision
reaches the market live.
"""

from __future__ import annotations

import asyncio
import bisect
import hashlib
import json
import shutil
import tempfile
import weakref
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from app.analysis.mtf import resample_stack, stack_for
from app.connectors.paper import PaperBroker, PaperConfig
from app.domain import (
    AutonomyLevel,
    Bar,
    DealKind,
    OrderStatus,
    OrderType,
    RiskSettings,
    Side,
    SwapMode,
    SymbolSpec,
    Timeframe,
    canonical_symbol,
)
from app.domain.sizing import money_at_risk, value_per_price_unit
from app.execution import ExecutionEngine, PermissionStore
from app.execution.management import Action
from app.lab.backtest.fx import DatedFx, FxRates, with_rates
from app.lab.costs import CostSettings, Slippage, spread_series
from app.news.events import EconomicEvent, Impact
from app.risk import RiskLedger, RiskManager, TradeRequest
from app.risk.ledger import trading_day
from app.strategies import Features, Signal, Strategy, run
from app.version import build_info

D0 = Decimal(0)


@dataclass
class Market:
    """One market's history. ``df`` has ts_open, open, high, low, close (BID) and optionally spread."""

    spec: SymbolSpec
    df: pd.DataFrame
    events: list[EconomicEvent] = field(default_factory=list)
    higher: dict[Timeframe, pd.DataFrame] | None = None  # None: built from ``df``
    rates: FxRates | None = None  # money of the market -> account money; None: found by ``with_rates``

    def __post_init__(self) -> None:
        """Refuse stand-in prices (gold futures for spot gold, ...): a test on another instrument proves nothing.
        Whoever loads prices writes what they are into ``df.attrs["instrument"]``."""
        of = self.df.attrs.get("instrument")
        if of is not None and canonical_symbol(str(of)) != canonical_symbol(self.spec.symbol):
            raise ValueError(
                f"These are prices of {of}, not of {self.spec.symbol}: test on the market you trade"
            )

    @property
    def symbol(self) -> str:
        return self.spec.symbol


@dataclass(frozen=True)
class BacktestConfig:
    timeframe: Timeframe
    start_balance: Decimal = Decimal(10_000)
    currency: str = "USD"
    risk: RiskSettings = field(default_factory=RiskSettings)
    costs: CostSettings = field(default_factory=CostSettings)
    gate_regime: bool = True
    trade_from: datetime | None = None  # earlier bars only warm the indicators up
    resume_after_halt: bool = True  # live: paper-only until reviewed; here: note it, resume next trading day

    def describe(self) -> dict[str, Any]:
        return {"timeframe": self.timeframe.value, "start_balance": str(self.start_balance), "currency": self.currency,
                "risk": self.risk.model_dump(mode="json"), "costs": self.costs.describe(),
                "gate_regime": self.gate_regime, "trade_from": self.trade_from.isoformat() if self.trade_from else None,
                "resume_after_halt": self.resume_after_halt}  # fmt: skip


@dataclass
class TradeRecord:
    symbol: str
    strategy_id: str
    side: str
    lots: float
    open_time: datetime
    open_price: float
    close_time: datetime
    close_price: float
    stop: float | None
    reason: str
    profit: float  # price P&L after spread and slippage (they are in the fill prices)
    commission: float  # negative = paid
    swap: float  # swaps and funding; negative = paid
    spread_cost: float  # estimates of what spread and slippage took (positive = cost)
    slippage_cost: float
    risk_money: float | None

    @property
    def net(self) -> float:
        return self.profit + self.commission + self.swap

    @property
    def gross(self) -> float:
        """What the trade would have made with no costs at all."""
        return self.net - self.commission - self.swap + self.spread_cost + self.slippage_cost

    @property
    def r(self) -> float | None:
        return self.net / self.risk_money if self.risk_money else None

    def to_dict(self) -> dict[str, Any]:
        d = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in self.__dict__.items()}
        return d | {"net": self.net, "gross": self.gross, "r": self.r}


@dataclass
class BacktestResult:
    config: BacktestConfig
    strategies: list[dict[str, Any]]
    symbols: list[str]
    trades: list[TradeRecord]
    equity: pd.DataFrame  # time, balance, equity, exposure, open_positions
    rejections: Counter[str]
    halts: list[tuple[datetime, str]]
    signals: int
    fingerprint: str
    start: datetime
    end: datetime

    @property
    def total_return(self) -> float:
        e = self.equity["equity"]
        return float(e.iloc[-1] / float(self.config.start_balance) - 1) if len(e) else 0.0


# ---------------------------------------------------------------- helpers


def asset_label(spec: SymbolSpec) -> str:
    return "crypto" if spec.asset_class.value.startswith("crypto") else spec.asset_class.value


_FEATURES: dict[tuple[int, str, str], tuple[weakref.ref[pd.DataFrame], Features]] = {}


def features_for(m: Market, tf: Timeframe) -> Features:
    """Causal features for one market, built once per (price data, timeframe, contract) and then re-used: the
    validation lab asks for them dozens of times. Strategies only read them."""
    key = (id(m.df), tf.value, m.spec.symbol)
    hit = _FEATURES.get(key)
    if hit is not None and hit[0]() is m.df and m.higher is None:
        return hit[1]
    f = _build_features(m, tf)
    if m.higher is None:
        for k in [k for k, (ref, _) in _FEATURES.items() if ref() is None]:
            del _FEATURES[k]
        _FEATURES[key] = (weakref.ref(m.df), f)
    return f


def _build_features(m: Market, tf: Timeframe) -> Features:
    ac = asset_label(m.spec)
    df = (
        m.df
        if "ts_close" in m.df
        else m.df.assign(ts_close=pd.to_datetime(m.df["ts_open"], utc=True) + tf.delta)
    )
    higher = m.higher
    if higher is None:
        higher = {} if tf.delta.days >= 7 else {
            k: v for k, v in resample_stack(df, stack_for(tf), ac).items() if k is not tf}  # fmt: skip
    swap = (
        (float(m.spec.swap_long), float(m.spec.swap_short)) if m.spec.swap_mode is not SwapMode.NONE else None
    )
    return Features(m.symbol, tf.value, df, digits=m.spec.digits, asset_class=ac, events=list(m.events),
                    higher=higher, swap=swap)  # fmt: skip


def _px(x: float, spec: SymbolSpec) -> Decimal:
    """Float price to the contract's tick grid."""
    tick = spec.tick_size
    return (Decimal(repr(float(x))) / tick).quantize(Decimal(1)) * tick


def bars_for(f: Features, spec: SymbolSpec, spread: np.ndarray[Any, Any]) -> list[Bar]:
    df = f.df
    o, h, lo, c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    to, tc = pd.to_datetime(df["ts_open"], utc=True), pd.to_datetime(df["ts_close"], utc=True)
    out = []
    for i in range(len(df)):
        op, hi, lw, cl = _px(o[i], spec), _px(h[i], spec), _px(lo[i], spec), _px(c[i], spec)
        out.append(Bar(ts_open=to[i].to_pydatetime(), ts_close=tc[i].to_pydatetime(), open=op, high=max(hi, op, cl),
                       low=min(lw, op, cl), close=cl, spread=_px(spread[i], spec)))  # fmt: skip
    return out


@cache
def code_version() -> str:
    """Hash of the code a backtest result depends on (lab, strategies, analysis, paper broker, risk, execution)."""
    packaged = build_info().get("code")
    if packaged:
        return str(packaged)  # the packaged app has no source files to hash
    root = Path(__file__).resolve().parents[2]
    h = hashlib.sha256()
    for sub in ("lab", "strategies", "analysis", "connectors/paper", "risk", "execution", "domain"):
        for p in sorted((root / sub).rglob("*.py")):
            h.update(p.relative_to(root).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()[:16]


def data_version(df: pd.DataFrame) -> str:
    cols = [c for c in ("ts_open", "open", "high", "low", "close", "spread") if c in df]
    return hashlib.sha256(pd.util.hash_pandas_object(df[cols], index=False).to_numpy().tobytes()).hexdigest()[
        :16
    ]


def fingerprint(strategies: Sequence[Strategy], markets: Sequence[Market], cfg: BacktestConfig) -> str:
    """Same data + same code + same settings = same fingerprint = same result (there is no randomness)."""
    body = {"code": code_version(), "config": cfg.describe(),
            "data": {m.symbol: data_version(m.df) for m in markets},
            "strategies": [{"id": s.id, "version": s.version, "params": s.p} for s in strategies]}  # fmt: skip
    rates = {m.symbol: hashlib.sha256(m.rates.times.tobytes() + m.rates.rates.tobytes()).hexdigest()[:16]
             for m in with_rates(markets, cfg.timeframe, cfg.currency) if m.rates is not None}  # fmt: skip
    if rates:
        body["fx"] = rates
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:20]


def _request(sig: Signal, spec: SymbolSpec, atr: float) -> TradeRequest:
    order = OrderType(sig.order_type)
    return TradeRequest(
        symbol=spec.symbol, side=Side(sig.side), stop=_px(sig.stop, spec) if sig.stop else None,
        target=_px(sig.targets[0], spec) if sig.targets else None,
        entry=None if order is OrderType.MARKET else _px(sig.entry, spec), order_type=order, origin="backtest",
        strategy_id=sig.strategy_id, atr=_px(atr, spec) if atr > 0 else None, wide_stop_ok=True,
    )  # fmt: skip


# ---------------------------------------------------------------- the run


def run_backtest(strategies: Strategy | Sequence[Strategy], markets: Market | Sequence[Market],
                 config: BacktestConfig) -> BacktestResult:  # fmt: skip
    strats = [strategies] if isinstance(strategies, Strategy) else list(strategies)
    mkts = [markets] if isinstance(markets, Market) else list(markets)
    return asyncio.run(_run(strats, mkts, config))


@dataclass
class _Book:
    """Per market: bars, spreads and the decisions waiting for the next open."""

    market: Market
    spec: SymbolSpec
    bars: list[Bar]
    spread: np.ndarray[Any, Any]
    atr: np.ndarray[Any, Any]
    by_bar: dict[int, list[Signal]]
    index: dict[datetime, int]


async def _run(strats: list[Strategy], mkts: list[Market], cfg: BacktestConfig) -> BacktestResult:
    tf, costs = cfg.timeframe, cfg.costs
    mkts = with_rates(mkts, tf, cfg.currency)
    fx = DatedFx([m.rates for m in mkts if m.rates is not None], cfg.currency)
    specs = []
    for m in mkts:
        s = m.spec
        if not costs.enabled:  # "before costs": no swaps or exchange fees either
            s = s.model_copy(update={"swap_mode": SwapMode.NONE, "taker_fee": None, "maker_fee": None})
        elif costs.multiple != 1.0:  # cost stress: charges grow, credits do not
            k = Decimal(str(costs.multiple))
            s = s.model_copy(
                update={
                    "swap_long": s.swap_long * k if s.swap_long < 0 else s.swap_long,
                    "swap_short": s.swap_short * k if s.swap_short < 0 else s.swap_short,
                    "taker_fee": s.taker_fee * k if s.taker_fee is not None else None,
                }
            )
        specs.append(s)
    news = [e.time_utc for m in mkts for e in m.events if e.impact is Impact.HIGH]
    slip = Slippage(costs, news)
    books: list[_Book] = []
    n_signals = 0
    for m, spec in zip(mkts, specs, strict=True):
        f = features_for(m, tf)
        start = 0
        if cfg.trade_from is not None:
            start = int(f.close_time.searchsorted(pd.Timestamp(cfg.trade_from)))
        spread = spread_series(f.df, spec, tf, costs)
        atr = f.ind("atr", 14)
        slip.add(spec.symbol, f.close_time, atr)
        by_bar: dict[int, list[Signal]] = {}
        for st in strats:
            if st.kind == "filter" or (st.asset_classes and asset_label(spec) not in st.asset_classes
                                        and spec.asset_class.value not in st.asset_classes):  # fmt: skip
                continue
            for sig in run(st, f, start=start, gate_regime=cfg.gate_regime).signals:
                by_bar.setdefault(sig.at, []).append(sig)
                n_signals += 1
        bars = bars_for(f, spec, spread)
        books.append(_Book(m, spec, bars, spread, atr, by_bar, {b.ts_open: i for i, b in enumerate(bars)}))

    broker = PaperBroker(specs, PaperConfig(account_id="backtest", currency=cfg.currency,
                                            starting_balance=cfg.start_balance,
                                            commission_per_lot_side=costs.commission_per_lot_side * Decimal(str(costs.multiple)) if costs.enabled else D0),
                         slippage=slip, fx=fx)  # fmt: skip
    await broker.connect()
    ledger = RiskLedger()
    ledger.state.settings = cfg.risk
    clock = {"now": books[0].bars[0].ts_open if books and books[0].bars else datetime.now(UTC)}
    perms = PermissionStore("backtest")
    perms.set_account_mode(AutonomyLevel.PAPER, clock["now"])
    tmp = Path(tempfile.mkdtemp(prefix="tc-backtest-"))
    engine = ExecutionEngine(live=None, paper=broker, risk=RiskManager(ledger, fx=fx), permissions=perms, data_dir=tmp,
                             clock=lambda: clock["now"], audit=lambda _e, _d: None)  # fmt: skip
    rejections: Counter[str] = Counter()
    halts: list[tuple[datetime, str]] = []
    expiries: dict[str, tuple[str, int]] = {}  # client order id -> (symbol, bars left)
    rows: list[tuple[datetime, float, float, float, int]] = []
    halted_day = None
    ended: set[str] = set()
    try:
        times = sorted({b.ts_open for bk in books for b in bk.bars})
        for t in times:
            live = [(bk, bk.index[t]) for bk in books if t in bk.index]
            clock["now"] = t
            fx.set_time(t)
            for bk, j in live:
                b = bk.bars[j]
                broker.mark(bk.spec.symbol, b.open, b.open + (b.spread or D0), t)
            for bk, j in live:
                await _act(engine, broker, bk, j, rejections, expiries)
            for bk, j in live:
                broker.feed_bar(bk.spec.symbol, bk.bars[j])
            now = max(bk.bars[j].ts_close for bk, j in live)
            clock["now"] = now
            fx.set_time(now)
            await engine.reconcile(paper=True)
            for bk, _j in live:
                await _expire(broker, bk.spec.symbol, expiries)
            acct = await broker.account()
            if ledger.state.halted:
                if halted_day is None:
                    halted_day = trading_day(now)
                    halts.append((now, ledger.state.halt_reason))
                elif cfg.resume_after_halt and trading_day(now) != halted_day:
                    ledger.resume_after_review(acct.equity)
                    halted_day = None
            positions = await broker.positions()
            exposure = D0
            for p in positions:
                spec = next(bk.spec for bk in books if bk.spec.symbol == p.symbol)
                exposure += value_per_price_unit(spec, p.lots, cfg.currency, fx) * p.open_price
            if cfg.trade_from is not None and now < cfg.trade_from:
                continue  # indicator warm-up: not part of the result
            rows.append((now, float(acct.balance), float(acct.equity),
                         float(exposure / acct.equity) if acct.equity > 0 else 0.0, len(positions)))  # fmt: skip
        # the test ends: close what is still open at the last price, so every result is a closed trade
        # (candles that end at Friday's close leave the clock on a shut market, which refuses orders: step just before it)
        if broker.state.now is not None:
            clock["now"] = broker.state.now = broker.state.now - timedelta(seconds=1)
            fx.set_time(clock["now"])
        for p in await broker.positions():
            if await engine.apply(Action("close", p.id, reason="end of test"), paper=True):
                ended.add(p.id)
        for w in await broker.orders():
            await broker.cancel(w.id)
        await engine.reconcile(paper=True)
        if rows:
            acct = await broker.account()
            left = len(await broker.positions())
            rows[-1] = (
                rows[-1][0],
                float(acct.balance),
                float(acct.equity),
                rows[-1][3] if left else 0.0,
                left,
            )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    trades = _trades(engine, broker, books, slip, ended, fx)
    eq = pd.DataFrame(rows, columns=["time", "balance", "equity", "exposure", "open_positions"])
    return BacktestResult(
        config=cfg, strategies=[s.info() for s in strats], symbols=[m.symbol for m in mkts], trades=trades,
        equity=eq, rejections=rejections, halts=halts, signals=n_signals, fingerprint=fingerprint(strats, mkts, cfg),
        start=eq["time"].iloc[0] if len(eq) else clock["now"], end=eq["time"].iloc[-1] if len(eq) else clock["now"],
    )  # fmt: skip


async def _act(engine: ExecutionEngine, broker: PaperBroker, bk: _Book, j: int, rejections: Counter[str],
               expiries: dict[str, tuple[str, int]]) -> None:  # fmt: skip
    """Decisions from bar j-1, at the open of bar j: exits first, then entries."""
    sigs = bk.by_bar.get(j - 1, [])
    if not sigs:
        return
    sym = bk.spec.symbol
    for sig in [s for s in sigs if s.kind == "exit"]:
        for p in await broker.positions():
            o = engine.orders.get(p.client_order_id)
            if p.symbol == sym and o is not None and o.strategy_id == sig.strategy_id:
                await engine.apply(Action("close", p.id, reason="strategy exit"), paper=True)
        for w in await broker.orders():
            o = engine.orders.get(w.client_order_id)
            if w.symbol == sym and o is not None and o.strategy_id == sig.strategy_id:
                await broker.cancel(w.id)
    for sig in [s for s in sigs if s.kind == "entry"]:
        order = await engine.submit(_request(sig, bk.spec, float(bk.atr[j - 1])), timeframe=None)
        if order.reasons:
            for r in order.reasons:
                rejections[r.split(" (")[0].split(":")[0]] += 1
        elif sig.order_type != "market" and sig.expires_bars:
            expiries[order.client_order_id] = (sym, sig.expires_bars)


async def _expire(broker: PaperBroker, symbol: str, expiries: dict[str, tuple[str, int]]) -> None:
    for coid, (sym, left) in list(expiries.items()):
        if sym != symbol:
            continue
        ack = broker.state.acks.get(coid)
        if ack is None or ack.status is not OrderStatus.WORKING:
            del expiries[coid]
        elif left <= 1:
            if ack.order_id:
                await broker.cancel(ack.order_id)
            del expiries[coid]
        else:
            expiries[coid] = (sym, left - 1)


def _trades(engine: ExecutionEngine, broker: PaperBroker, books: list[_Book], slip: Slippage,
            ended: set[str], fx: DatedFx) -> list[TradeRecord]:  # fmt: skip
    owner = {}  # position id -> the entry order's client id (close acks also carry a position id: skip them)
    for coid in engine.orders:
        ack = broker.state.acks.get(coid)
        if ack is not None and ack.position_id:
            owner[ack.position_id] = coid
    spec_of = {bk.spec.symbol: bk for bk in books}
    deals: dict[str, list[Any]] = {}
    for d in broker.state.deals:
        if d.position_id:
            deals.setdefault(d.position_id, []).append(d)
    out = []
    for pid, ds in deals.items():
        entry = next((d for d in ds if d.kind is DealKind.ENTRY), None)
        exits = [d for d in ds if d.kind is DealKind.EXIT]
        if entry is None or not exits or sum((d.lots for d in exits), D0) < entry.lots:
            continue  # still open at the end
        bk = spec_of[entry.symbol]
        spec = bk.spec
        o = engine.orders.get(owner.get(pid, ""))
        lots = entry.lots
        fx.set_time(entry.time)
        vpu = float(value_per_price_unit(spec, lots, broker.config.currency, fx))
        last = exits[-1]
        i = bk.index.get(entry.time, None)
        if i is None:  # filled inside a bar (pending order): spread of that bar
            i = max(0, bisect.bisect_right([b.ts_open for b in bk.bars], entry.time) - 1)
        market_exit = last.reason is not None and last.reason.value not in ("take_profit",)
        s_in = (
            slip.points(spec, entry.time)
            if o is None or o.intent.type is OrderType.MARKET or o.intent.type is OrderType.STOP
            else 0.0
        )
        s_out = slip.points(spec, last.time) if market_exit else 0.0
        stop = o.intent.stop_loss if o is not None else None
        out.append(TradeRecord(
            symbol=spec.symbol, strategy_id=(o.strategy_id or "?") if o is not None else "?",
            side=entry.side.value if entry.side else "?", lots=float(lots), open_time=entry.time,
            open_price=float(entry.price or 0), close_time=last.time, close_price=float(last.price or 0),
            stop=float(stop) if stop is not None else None,
            reason="end of test" if pid in ended else (
                ("exit signal" if last.reason.value == "manual" else last.reason.value) if last.reason else ""),
            profit=float(sum((d.profit for d in exits), D0)), commission=float(sum((d.commission for d in ds), D0)),
            swap=float(sum((d.swap for d in ds), D0)), spread_cost=float(bk.spread[i]) * vpu,
            slippage_cost=(s_in + s_out) * vpu,
            risk_money=float(money_at_risk(spec, lots, entry.price, stop, broker.config.currency, fx))
            if stop is not None and entry.price is not None else None,
        ))  # fmt: skip
    out.sort(key=lambda t: (t.open_time, t.symbol))
    return out
