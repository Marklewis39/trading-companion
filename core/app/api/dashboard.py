"""T22: data for the full dashboard window: home cards, market detail ("why is it moving?"), the chart with its
overlays, trade ideas with the trade ticket breakdown, and the news calendar. Read-only: nothing here places,
changes or cancels an order."""

from __future__ import annotations

import asyncio
import math
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import numpy as np

from app.analysis.indicators.functions import ema
from app.analysis.mtf import STACKS, stack_for
from app.bridges.mt5_panel import Test, saved_tests
from app.connectors.errors import ConnectorError, MarketClosed
from app.data.frames import bars_to_frame
from app.domain import Side, Timeframe
from app.domain.sizing import lots_for_risk, margin_required, value_per_price_unit
from app.domain.symbols import canonical_symbol
from app.news.events import EconomicEvent
from app.news.risk import window_for
from app.risk.costs import round_trip_costs

if TYPE_CHECKING:
    from app.api.glue import PlanService

IDEAS_TTL = 120.0  # seconds: a scan of the whole watchlist is costly; ideas change at bar closes anyway
CHART_MAX = 1000
# no H4: it needs weekly history, and MT5 answers nobody (the strategies included) for seconds while it loads that
BEST_TIMEFRAMES = (Timeframe.D1, Timeframe.H1)
BEST_START = (
    20,
    780,
)  # seconds after a quarter hour: a scan started then ends before the strategies' next check
MAX_COST_SHARE = 0.15  # costs above this share of the money at risk make a trade a poor choice


def _f(x: Decimal | float | None, digits: int = 2) -> str | None:
    return None if x is None else f"{float(x):.{digits}f}"


def pip_size(digits: int) -> float:
    """10 points for 5/3-digit FX quotes, else one point (same rule as the strategies)."""
    point = 10.0**-digits
    return point * (10 if digits in (3, 5) else 1)


# ---------------------------------------------------------------- home


async def home(svc: PlanService) -> dict[str, Any]:
    """Account cards: balance, equity, today's result and how much of today's loss limit is used."""
    e = svc.engine
    settings = e.risk.ledger.state.settings
    now = svc.clock()
    midnight = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    closed = e.journal.trades(midnight) if e.journal is not None else []
    accounts = []
    for venue, conn in (("live", e.live), ("paper", e.paper)):
        if conn is None:
            continue
        try:
            a = await conn.account()
            positions = await svc.positions(venue == "paper")
        except ConnectorError:
            continue
        open_pnl = sum((Decimal(p["pnl"]) for p in positions if p["pnl"] is not None), Decimal(0))
        realised = sum((t.net for t in closed if t.tags.get("venue", "paper") == venue), Decimal(0))
        today = realised + open_pnl
        start = a.equity - today  # equity at the start of the day, as far as this app knows
        limit = start * settings.daily_loss_lock if start > 0 else Decimal(0)
        used = float(max(Decimal(0), -today) / limit) if limit > 0 else 0.0
        advice = svc.recovery_advice(venue)
        accounts.append({"venue": venue, "account": a.account_id, "currency": a.currency,
                         "balance": _f(a.balance), "equity": _f(a.equity), "today_pnl": _f(today),
                         "today_pct": float(today / start) if start > 0 else None, "open_positions": len(positions),
                         "loss_limit": _f(limit), "loss_limit_pct": float(settings.daily_loss_lock),
                         "loss_used": min(used, 1.0),
                         "recovery": advice.to_dict(a.currency) if advice else None})  # fmt: skip
    return {"accounts": accounts, "mode": e.permissions.effective(None).value,
            "kill_switch": e.risk.ledger.state.kill_switch, "risk_per_trade": float(settings.risk_per_trade)}  # fmt: skip


# ---------------------------------------------------------------- news


def _event(e: EconomicEvent, window: tuple[datetime, datetime] | None = None) -> dict[str, Any]:
    return {"title": e.title, "currency": e.currency, "time_utc": e.time_utc.isoformat(), "impact": e.impact.value,
            "tier": int(e.tier), "actual": e.actual, "forecast": e.forecast, "previous": e.previous, "unit": e.unit,
            "surprise_text": surprise_text(e),
            "no_trade_from": window[0].isoformat() if window else None,
            "no_trade_until": window[1].isoformat() if window else None}  # fmt: skip


def _window(svc: PlanService, e: EconomicEvent) -> tuple[datetime, datetime] | None:
    gate = svc.engine.risk.news
    settings = getattr(gate, "settings", None)
    return window_for(e, settings) if settings is not None else None


def upcoming(svc: PlanService, symbol: str, days: int = 7) -> list[dict[str, Any]]:
    """The next ``days`` of medium/high-impact events that move this market, with the no-trade window each one
    creates (T08 part D: the upcoming-events strip)."""
    if svc.calendar is None:
        return []
    return [_event(e, _window(svc, e)) for e in svc.calendar.upcoming(symbol, days=max(1, min(days, 14)))]


def surprise_text(e: EconomicEvent) -> str | None:
    """'US CPI came in at 3.4% against 3.1% expected (higher than expected).' None until it is released."""
    if e.actual is None:
        return None
    u = e.unit or ""
    if e.forecast is None:
        return f"{e.currency} {e.title} came in at {e.actual:g}{u}."
    if math.isclose(e.actual, e.forecast, rel_tol=1e-9, abs_tol=1e-12):
        how = "as expected"
    else:
        how = "higher than expected" if e.actual > e.forecast else "lower than expected"
    good = ""
    if e.z_surprise is not None and abs(e.z_surprise) >= 1:
        good = f", a surprise usually read as {'good' if e.z_surprise > 0 else 'bad'} for the {e.currency}"
    return (
        f"{e.currency} {e.title} came in at {e.actual:g}{u} against {e.forecast:g}{u} expected ({how}{good})."
    )


def calendar(svc: PlanService, hours: int = 48) -> list[dict[str, Any]]:
    """Medium and high impact events for the watchlist's currencies, from 6 hours ago to ``hours`` ahead."""
    cal = svc.calendar
    if cal is None:
        return []
    now = svc.clock()
    seen: dict[str, EconomicEvent] = {}
    for sym in svc.watchlist:
        for ev in cal.for_symbol(
            sym, now - timedelta(hours=6), now + timedelta(hours=max(1, min(hours, 168)))
        ):
            if ev.impact.value in ("medium", "high"):
                seen[ev.value_id] = ev
    return [_event(e, _window(svc, e)) for e in sorted(seen.values(), key=lambda x: x.time_utc)]


# ---------------------------------------------------------------- market detail


async def market_detail(svc: PlanService, symbol: str, paper: bool | None = None) -> dict[str, Any]:
    """One market: the trend on each timeframe, the next event and "why is it moving?" (last release, unusual move)."""
    conn, _ = svc.conn(paper)
    symbol = await svc.resolve(conn, symbol)
    spec = next(s for s in await conn.list_symbols() if s.symbol == symbol)
    mkt = await svc.market(conn, symbol, spec.digits, spec.asset_class.value)
    now = svc.clock()
    layers = [{"timeframe": x.timeframe.value, "role": x.role, "label": x.label, "direction": x.direction,
               "phase": x.phase, "volatility": x.volatility} for x in mkt.layers]  # fmt: skip
    why: list[str] = []
    unusual = None
    d1 = [b for b in await conn.get_bars(symbol, Timeframe.D1, now - timedelta(days=60), now)]
    if len(d1) >= 16:
        ranges = np.array([float(b.high - b.low) for b in d1[:-1] if b.complete][-14:])
        today = d1[-1]
        move = float(today.close - today.open)
        if len(ranges) and ranges.mean() > 0:
            ratio = abs(move) / float(ranges.mean())
            if ratio >= 1.5:
                unusual = (f"Unusual move: {'up' if move > 0 else 'down'} {abs(move):.{spec.digits}f} today, "
                           f"{ratio:.1f} times a normal day's range.")  # fmt: skip
                why.append(unusual)
    last = None
    if svc.calendar is not None:
        past = [
            e for e in svc.calendar.for_symbol(symbol, now - timedelta(days=2), now) if e.actual is not None
        ]
        past = [e for e in past if e.impact.value in ("medium", "high")]
        if past:
            last = max(past, key=lambda e: e.time_utc)
            txt = surprise_text(last)
            if txt:
                why.append(txt)
    news = svc.news.why(symbol) if svc.news is not None else {"headlines": [], "shock": None}
    if news["shock"] is not None:
        why.insert(0, news["shock"]["text"] + ".")
    if news["headlines"]:
        top = news["headlines"][0]
        why.append(f"In the news: '{top['title']}' ({top['source']}).")
    if not why:
        why.append(
            "No big news or unusual move in the last two days: the price is moving on ordinary trading."
        )
    ev = svc.next_event(symbol)
    return {"symbol": symbol, "market": mkt.summary(), "tradeable": mkt.tradeable, "layers": layers,
            "levels": mkt.levels_text(), "why": why, "unusual": unusual,
            "last_event": None if last is None else _event(last),
            "next_event": None if ev is None else _event(ev, _window(svc, ev)),
            "headlines": news["headlines"], "shock": news["shock"], "upcoming": upcoming(svc, symbol),
            "paused": svc.news_block(symbol)}  # fmt: skip


# ---------------------------------------------------------------- chart


def _times(frame: Any) -> list[int]:
    return [int(t.timestamp()) for t in frame["ts_open"]]


async def chart(svc: PlanService, symbol: str, tf: Timeframe = Timeframe.H1, count: int = 300,
                paper: bool | None = None, until: datetime | None = None) -> dict[str, Any]:  # fmt: skip
    """Candles, 50/200 moving averages, the chart reading's drawings (zones, gaps, order blocks, structure
    labels), the strategy ideas as markers and a plain-language read. Times are UTC seconds.
    ``until`` shows the chart as it stood at a past moment (replaying a journal trade)."""
    from app.api.glue import PLAN_BARS, PlanError

    count = max(50, min(count, CHART_MAX))
    conn, _ = svc.conn(paper)
    symbol = await svc.resolve(conn, symbol)
    spec = next(s for s in await conn.list_symbols() if s.symbol == symbol)
    past = until is not None and until < svc.clock()
    now = until if past and until is not None else svc.clock()
    raw = await conn.get_bars(symbol, tf, now - tf.delta * PLAN_BARS * 2 - timedelta(days=7), now)
    done = [b for b in raw if b.complete and (not past or b.ts_close <= now)][-PLAN_BARS:]
    if len(done) < 300:
        raise PlanError(f"Not enough price history for {symbol} yet ({len(done)} bars)")
    frame = bars_to_frame(done)
    layers = await svc.frames(conn, symbol, STACKS[stack_for(tf)], now, {tf: frame})
    cal = svc.calendar
    events = cal.for_symbol(symbol, now - timedelta(days=2), now + timedelta(days=1)) if cal else []
    rd = await asyncio.to_thread(svc.read, spec, tf, frame, layers, events)
    times = _times(frame)
    n = len(times)
    first = max(0, n - count)
    t0 = times[first]

    def at(i: int | None) -> int:
        return t0 if i is None or i < first else times[min(i, n - 1)]

    closes = frame["close"].to_numpy(dtype=float)
    out_bars = [{"time": times[i], "open": float(frame["open"].iat[i]), "high": float(frame["high"].iat[i]),
                 "low": float(frame["low"].iat[i]), "close": float(closes[i])} for i in range(first, n)]  # fmt: skip
    forming = [] if past else [b for b in raw if not b.complete]
    get_forming = None if past else getattr(conn, "forming_bar", None)
    if not forming and get_forming is not None:  # shown on the chart only; the reading above used closed bars
        b = await get_forming(symbol, tf)
        forming = [b] if b is not None else []
    if forming and int(forming[-1].ts_open.timestamp()) > times[-1]:
        b = forming[-1]
        out_bars.append({"time": int(b.ts_open.timestamp()), "open": float(b.open), "high": float(b.high),
                         "low": float(b.low), "close": float(b.close), "forming": True})  # fmt: skip

    def line(values: Any) -> list[dict[str, float | int]]:
        return [
            {"time": times[i], "value": float(values[i])} for i in range(first, n) if math.isfinite(values[i])
        ]

    obj = rd.chart.chart_objects()
    boxes = [{"from": b["from"], "to": b["to"], "start": at(b["start"]), "kind": b["kind"], "text": b["text"]}
             for b in obj["boxes"] if b["from"] is not None and b["to"] is not None]  # fmt: skip
    lines = [{"price": x["price"], "start": at(x["start"]), "end": at(x["end"]), "kind": x["kind"], "text": x["text"]}
             for x in obj["lines"]]  # fmt: skip
    labels = [{"time": at(x["bar"]), "price": x["price"], "kind": x["kind"], "direction": x["direction"],
               "text": x["text"]} for x in obj["labels"] if x["bar"] >= first]  # fmt: skip
    view = svc.strategy_view(rd.signals, rd.rec, rd.range)
    markers = [{"time": at(s.at), "side": s.side, "name": s.strategy_name, "entry": s.entry, "stop": s.stop,
                "targets": s.targets, "text": "; ".join(s.rationale[:3]), "skipped": s.skip_reason or None}
               for s in rd.signals if s.at >= first]  # fmt: skip
    return {"symbol": symbol, "timeframe": tf.value, "digits": spec.digits, "bars": out_bars,
            "ema50": line(ema(closes, 50)), "ema200": line(ema(closes, 200)),
            "overlays": {"boxes": boxes, "lines": lines, "labels": labels}, "markers": markers,
            "explain": {"market": rd.mtf.summary(), "levels": rd.mtf.levels_text(), "chart": rd.chart.summary(),
                        "tradeable": rd.mtf.tradeable},
            "strategies": view}  # fmt: skip


# ---------------------------------------------------------------- ideas


def ticket(spec: Any, side: Side, entry: Decimal, stop: Decimal, target: Decimal, budget: Decimal, equity: Decimal,
           spread: Decimal, account_ccy: str, fx: Any = None) -> dict[str, Any]:  # fmt: skip
    """The trade ticket breakdown, always in this order: where it is wrong, the cost if wrong (= 1R), how the size
    follows from it, the capital used (which is not the risk) and the win rate the target needs after costs."""
    digits = spec.digits
    pip = spec.pip_size_override or Decimal(str(pip_size(digits)))
    stop_dist = abs(entry - stop)
    pips = stop_dist / pip if pip > 0 else Decimal(0)
    sized = lots_for_risk(spec, budget, entry, stop, account_ccy, fx)
    out: dict[str, Any] = {"stop": _f(stop, digits), "entry": _f(entry, digits), "target": _f(target, digits),
                           "stop_pips": _f(pips, 1), "budget": _f(budget), "ok": sized.ok}  # fmt: skip
    if not sized.ok:
        out["problem"] = (
            f"Even the smallest size ({spec.lot_min} lots) would risk {sized.min_lot_risk:.2f}, more than the "
            f"{budget:.2f} your risk rule allows. Skip it or practise it on paper."
        )
        return out
    lots, risk = sized.lots, sized.risk
    vpu = value_per_price_unit(spec, lots, account_ccy, fx)
    per_pip = vpu * pip
    notional = lots * spec.contract_size * entry
    margin = margin_required(spec, lots, entry, account_ccy, fx)
    costs = round_trip_costs(spec, side, lots, entry, spread, account_ccy, fx=fx).total
    reward = abs(target - entry) * vpu
    r = float(abs(target - entry) / stop_dist) if stop_dist > 0 else 0.0
    # win share p where p x (reward - costs) = (1 - p) x (risk + costs)
    be = float((risk + costs) / (reward + risk)) if reward + risk > 0 else 1.0
    out |= {"lots": str(lots), "risk": _f(risk), "risk_pct": float(risk / equity) if equity > 0 else None,
            "per_pip": _f(per_pip), "notional": _f(notional), "notional_ccy": spec.quote, "margin": _f(margin),
            "costs": _f(costs), "reward": _f(reward - costs), "r": round(r, 2), "breakeven": be,
            "lines": [
                f"Wrong if price reaches {_f(stop, digits)}.",
                f"Cost of this trade if wrong: {risk:.2f} {account_ccy} ({float(risk / equity):.2%}) = 1R.",
                f"{risk:.2f} ÷ {pips:.1f} pips = {per_pip:.2f} {account_ccy}/pip → {lots} lots.",
                f"Capital used: margin {margin:.2f} {account_ccy} on a position worth {notional:,.2f} "
                f"{spec.quote}. This is not your risk.",
                f"Target {r:.1f}R → needs to win {be:.0%} of the time after costs.",
            ]}  # fmt: skip
    return out


class IdeaCache:
    def __init__(self) -> None:
        self.at = 0.0
        self.key: tuple[str, ...] = ()
        self.rows: list[dict[str, Any]] = []
        self.lock = asyncio.Lock()


async def ideas(svc: PlanService, cache: IdeaCache, tf: Timeframe = Timeframe.H1,
                paper: bool | None = None) -> dict[str, Any]:  # fmt: skip
    """Current ideas from the tested strategy library on every watched market, each with its trade ticket at the
    user's risk per trade. Kept for two minutes."""
    from app.api.glue import PlanError, bar_id

    key = (tf.value, str(paper), str(bar_id(svc.clock(), tf)), *svc.watchlist)
    async with cache.lock:
        if cache.key == key and time.monotonic() - cache.at < IDEAS_TTL:
            for r in cache.rows:  # news pauses change by the minute: re-check them on every read
                svc.news_skip(r, r["symbol"])
            return {"ideas": cache.rows, "markets": len(svc.watchlist), "cached": True,
                    "warning": svc.calendar_warning()}  # fmt: skip
        conn, _ = svc.conn(paper)
        account = await conn.account()
        specs = {s.symbol: s for s in await conn.list_symbols()}
        budget = account.equity * svc.engine.risk.ledger.state.settings.risk_per_trade
        rows: list[dict[str, Any]] = []
        for want in svc.watchlist:
            try:
                a = await svc.analysis(want, tf, paper)
                q = await conn.quote(a["symbol"])
            except (PlanError, ConnectorError, MarketClosed, StopIteration):
                continue
            spec = specs.get(a["symbol"])
            if spec is None:
                continue
            for s in a["strategies"]["signals"]:
                if s.get("stop") is None or not s.get("targets"):
                    continue
                side = Side.BUY if s["side"] == "buy" else Side.SELL
                entry = (
                    Decimal(str(s["entry"]))
                    if s["order_type"] != "market"
                    else (q.ask if side is Side.BUY else q.bid)
                )
                tk = ticket(spec, side, entry, Decimal(str(s["stop"])), Decimal(str(s["targets"][0])), budget,
                            account.equity, q.spread, account.currency, svc.engine.risk.fx)  # fmt: skip
                rows.append(s | {"symbol": a["symbol"], "timeframe": tf.value, "market": a["market"],
                                 "currency": account.currency, "ticket": tk})  # fmt: skip
        rows.sort(key=lambda r: (r.get("skipped") is not None, -(r.get("p_win") or {}).get("point", 0.0)))
        cache.rows, cache.key, cache.at = rows, key, time.monotonic()
        return {"ideas": rows, "markets": len(svc.watchlist), "cached": False,
                "as_of": datetime.now(UTC).isoformat(), "warning": svc.calendar_warning()}  # fmt: skip


def rank(rows: list[dict[str, Any]], tests: list[Test]) -> list[dict[str, Any]]:
    """Ideas from least to most problematic, each with its saved test, its cost and what speaks against it."""
    known = {(t.strategy, t.symbol, t.timeframe): t for t in tests}
    out: list[dict[str, Any]] = []
    for r in rows:
        t = known.get((r["id"], canonical_symbol(r["symbol"]), r["timeframe"]))
        tk = r["ticket"]
        cost = float(tk["costs"]) / float(tk["risk"]) if tk["ok"] and float(tk["risk"]) > 0 else None
        against = [x for x in (r.get("skipped"), tk.get("problem")) if x]
        if cost is not None and cost > MAX_COST_SHARE:
            against.append(f"Costs are too high: they take {cost:.0%} of the money at risk.")
        if t is None:
            against.append("This strategy has no saved test on this market and timeframe.")
        elif not t.good:
            against.append(f"Its past test is not good enough: {t.text()}.")
        out.append(r | {"against": against, "cost_share": cost, "test": t.text() if t else None,
                        "_key": (len(against), -(t.each if t else 0.0), 1.0 if cost is None else cost)})  # fmt: skip
    out.sort(key=lambda r: r.pop("_key"))
    return out


async def best(svc: PlanService, caches: dict[Timeframe, IdeaCache]) -> dict[str, Any]:
    """Advice only: the least bad setup right now over the watched markets, and whether it is good enough to trade."""
    from app.api.glue import PlanError

    now = svc.clock()
    into = now.timestamp() % 900
    if not BEST_START[0] <= into <= BEST_START[1]:
        ready = now + timedelta(seconds=(BEST_START[0] - into) % 900)
        raise PlanError(
            f"The bot's own strategies check the market around each quarter hour. Try again at {ready.astimezone():%H:%M:%S}."
        )
    rows: list[dict[str, Any]] = []
    for tf in BEST_TIMEFRAMES:
        rows += (await ideas(svc, caches[tf], tf))["ideas"]
    tests = await asyncio.to_thread(saved_tests, svc.engine.data_dir / "backtests")
    ranked = rank(rows, tests)
    top = ranked[0] if ranked else None
    return {"good": top is not None and not top["against"], "idea": top, "setups": len(ranked),
            "markets": len(svc.watchlist), "warning": svc.calendar_warning()}  # fmt: skip
