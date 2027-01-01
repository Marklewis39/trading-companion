"""The Trade Planner (T28): fill the plan, let the risk manager check it, simulate it, give an honest verdict
with reasons and better alternatives, and handle the decision (re-simulate, paper, place, cancel)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

import numpy as np
import pandas as pd
from pydantic import Field

from app.domain import Direction, OrderAck, OrderIntent, Quote, Side, TradePlanRequest
from app.domain.base import DomainModel
from app.domain.market_hours import funding_times_between, rollovers_between, swap_multiplier
from app.domain.money import ZERO, uuid7
from app.domain.sizing import swap_per_night
from app.news import Impact, Tier
from app.risk import MarketContext, RiskManager, TradeRequest
from app.risk.costs import breakeven_win_rate

from .fill import FilledPlan, PlanContext, closure_steps, fill, open_bar_times
from .montecarlo import BarReturns, Carry, Jump, SimResult, TradeSpec, historical_base_rate, simulate

PLAN_LIFETIME = timedelta(minutes=2)
MIN_P_TARGET = 0.35  # optimiser: alternatives must keep at least this chance of reaching the target


class Verdict(StrEnum):
    GO = "go"
    CAUTION = "caution"
    WARN = "warn"
    BLOCKED = "blocked"


class Suggestion(DomainModel):
    text: str
    p_target: float
    ev: Decimal
    stop: Decimal | None = None
    target_profit: Decimal | None = None
    time_limit: timedelta | None = None
    direction: Direction | None = None


class SimSummary(DomainModel):
    paths: int
    p_target: float
    p_target_range: tuple[float, float]
    p_stop: float
    p_timeout: float
    ev: Decimal
    median: Decimal
    p5: Decimal
    p95: Decimal
    hold_bars: float
    breakeven: float
    base_rate: float | None = None
    base_rate_range: tuple[float, float] | None = None
    base_rate_n: int = 0
    crash_days: bool = False


class TradePlan(DomainModel):
    id: str = Field(default_factory=lambda: str(uuid7()))
    created_at: datetime
    expires_at: datetime
    request: TradePlanRequest
    symbol: str
    side: Side | None
    direction_reason: str
    timeframe: str
    entry: Decimal
    stop: Decimal
    target: Decimal
    lots: Decimal
    risk_money: Decimal
    reward_money: Decimal
    costs: Decimal
    margin: Decimal
    stop_basis: str
    realism: float
    verdict: Verdict
    reasons: list[str]
    warnings: list[str] = Field(default_factory=list)
    suggestions: list[Suggestion] = Field(default_factory=list)
    sim: SimSummary | None = None
    intent: OrderIntent | None = None  # set only when the risk manager approved the plan
    explain: dict[str, str] = Field(default_factory=dict)  # plain words for every number (Learn mode)
    chart: list[str] = Field(
        default_factory=list
    )  # what the chart shows (T10): trend, nearest levels, recent events
    # multi-timeframe summary sentence (T11), e.g. "Gold is in an uptrend on the daily chart, ..."
    market: str = ""
    # what the T12 strategy library says right now (ensemble verdict + signals)
    strategies: dict[str, Any] | None = None

    @property
    def stop_distance(self) -> Decimal:
        return abs(self.entry - self.stop)


@dataclass
class PlannerOptions:
    paths: int = 10_000
    optimiser_paths: int = 2_000
    seed: int | None = None
    optimise: bool | None = None  # None: only when the verdict is Warn


def _d(x: float) -> Decimal:
    return Decimal(str(round(x, 2)))


@dataclass
class Planner:
    risk: RiskManager
    options: PlannerOptions = field(default_factory=PlannerOptions)

    # ---------------------------------------------------------------- simulation inputs

    def _history(self, ctx: PlanContext) -> BarReturns:
        b = ctx.bars
        return BarReturns.from_ohlc(
            *(np.asarray(b[c].to_numpy(dtype="float64")) for c in ("open", "high", "low", "close"))
        )

    def _jumps_and_carries(self, req: TradePlanRequest, ctx: PlanContext, f: FilledPlan, hist: BarReturns,
                           n_paths: int, rng: np.random.Generator) -> tuple[tuple[Jump, ...], tuple[Carry, ...], list[str]]:  # fmt: skip
        times = open_bar_times(ctx.spec, ctx.now, req.time_limit, f.timeframe)
        warnings: list[str] = []
        jumps: list[Jump] = []
        carries: list[Carry] = []
        if not len(times):
            return (), (), warnings

        def step_of(t: datetime) -> int:
            return int(np.searchsorted(times.asi8, pd.Timestamp(t).value, side="right")) - 1

        end = ctx.now + req.time_limit
        # news: a symmetric jump of 3 x ATR(M15) at the release (until T08 part B supplies real reactions)
        atr15 = float(f.atr) * math.sqrt(15 * 60 / f.timeframe.seconds) if f.atr > 0 else 0.0
        for e in ctx.events:
            if ctx.now <= e.time_utc < end and (e.tier is Tier.ONE or e.impact is Impact.HIGH):
                size = 3 * atr15 / float(f.entry)
                jumps.append(
                    Jump(step_of(e.time_utc), rng.choice(np.array([-size, size]), n_paths).astype(np.float64))
                )
                warnings.append(
                    f"{e.label} is due {e.time_utc:%a %H:%M} UTC, inside your time limit: prices can jump"
                )
        # weekend / closure gaps, drawn from this market's own past gaps
        closures = closure_steps(times)
        if closures:
            b = ctx.bars
            gap_mask = (b["ts_open"].diff().dt.total_seconds() > 6 * 3600).to_numpy()[1:]
            past = hist.o[gap_mask[: len(hist.o)]]
            for st in closures:
                sizes = (
                    rng.choice(past, n_paths) if len(past) >= 10 else rng.normal(0.0, hist.sigma * 6, n_paths)
                )
                jumps.append(Jump(st, sizes))
            warnings.append(
                "The market closes during your time limit (weekend): it can reopen past your stop"
            )
        # carry: swap at rollovers, funding on perpetuals (charged to paths still open)
        side = f.side or Side.BUY
        spec = ctx.spec
        per_night = swap_per_night(spec, side, f.lots, ctx.account.currency, ctx.fx)
        if per_night:
            for r in rollovers_between(ctx.now, end):
                cost = float(-per_night * swap_multiplier(r, spec.swap_triple_weekday))
                if cost:
                    carries.append(Carry(step_of(r), cost))
        if spec.funding_interval_hours and ctx.funding_rate is not None:
            notional = float(f.lots * spec.contract_size * f.entry)
            for t in funding_times_between(ctx.now, end, spec.funding_interval_hours):
                carries.append(Carry(step_of(t), float(ctx.funding_rate) * notional * side.sign))
        return tuple(jumps), tuple(carries), warnings

    def _simulate(
        self, req: TradePlanRequest, ctx: PlanContext, f: FilledPlan, paths: int
    ) -> tuple[SimResult, list[str]]:
        assert f.side is not None
        hist = self._history(ctx)
        rng = np.random.default_rng(self.options.seed)
        jumps, carries, warnings = self._jumps_and_carries(req, ctx, f, hist, paths, rng)
        vpu = float(f.reward_money / abs(f.target - f.entry)) if f.target != f.entry else 0.0
        spread_cost = float(ctx.quote.spread) * vpu
        trade = TradeSpec(
            direction=f.side.sign,
            entry_bid=float(ctx.quote.bid),
            spread=float(ctx.quote.spread),
            stop=float(f.stop),
            target=float(f.target),
            money_per_price_unit=vpu,
            # spread is already in the prices; overnight fees are charged night by night in ``carries``
            fixed_costs=max(float(f.costs - f.swap) - spread_cost, 0.0),
        )
        block = max(1, int(8 * 3600 / f.timeframe.seconds))  # one trading session
        res = simulate(trade, hist, max(f.n_steps, 1), n_paths=paths, block=block,
                       target_sigma=hist.ewma_sigma(), jumps=jumps, carries=carries, seed=self.options.seed)  # fmt: skip
        return res, warnings

    # ---------------------------------------------------------------- the plan

    def plan(self, req: TradePlanRequest, ctx: PlanContext) -> TradePlan:
        settings = self.risk.settings
        f = fill(req, ctx, settings)
        reasons: list[str] = []
        warnings: list[str] = list(f.notes)
        suggestions: list[Suggestion] = []
        sim_summary: SimSummary | None = None
        intent: OrderIntent | None = None
        verdict = Verdict.CAUTION

        if f.side is None:
            reasons.append(f.direction_reason)
            for d in (Direction.BUY, Direction.SELL):
                alt = req.model_copy(update={"direction": d})
                fa = fill(alt, ctx, settings)
                if fa.side and fa.lots > 0 and not fa.problems:
                    res, _ = self._simulate(alt, ctx, fa, self.options.optimiser_paths)
                    suggestions.append(Suggestion(text=f"{d.value.title()}: {res.p_target:.0%} chance of reaching the target first",
                                                  p_target=res.p_target, ev=_d(res.ev), direction=d))  # fmt: skip
            return self._build(req, ctx, f, verdict, reasons, warnings, suggestions, None, None)

        if f.problems:
            return self._build(
                req,
                ctx,
                f,
                Verdict.BLOCKED,
                ["I can't build this plan: " + p for p in f.problems],
                warnings,
                [],
                None,
                None,
            )

        decision = self.risk.evaluate(
            TradeRequest(
                symbol=ctx.spec.symbol,
                side=f.side,
                stop=f.stop,
                target=f.target,
                lots=f.lots,
                origin="planner",
                strategy_id=ctx.strategy.strategy_id if ctx.strategy else None,
                expected_hold=req.time_limit,
                atr=f.atr if f.atr > 0 else None,
            ),
            MarketContext(account=ctx.account, spec=ctx.spec, quote=ctx.quote, now=ctx.now),
        )
        warnings += decision.warnings
        res, sim_warn = self._simulate(req, ctx, f, self.options.paths)
        warnings += sim_warn
        be = float(breakeven_win_rate(f.risk_money, f.reward_money, f.costs))
        base = None
        if f.atr > 0:
            b = ctx.bars
            arrs = [np.asarray(b[c].to_numpy(dtype="float64")) for c in ("close", "high", "low")]
            from app.analysis.indicators.functions import atr as atr_fn

            a = atr_fn(arrs[1], arrs[2], arrs[0], 14)
            base = historical_base_rate(arrs[0], arrs[1], arrs[2], a, f.side.sign,
                                        float(f.stop_distance_atr), float(f.target_distance_atr), max(f.n_steps, 1))  # fmt: skip
        sim_summary = SimSummary(
            paths=res.n, p_target=res.p_target, p_target_range=res.interval(res.p_target), p_stop=res.p_stop,
            p_timeout=res.p_timeout, ev=_d(res.ev), median=_d(res.percentile(50)), p5=_d(res.percentile(5)),
            p95=_d(res.percentile(95)), hold_bars=res.mean_bars_held, breakeven=be,
            base_rate=base.p if base and base.n else None, base_rate_range=base.interval if base and base.n else None,
            base_rate_n=base.n if base else 0, crash_days=res.crash_days,
        )  # fmt: skip
        if res.crash_days:
            warnings.append(
                "The price history used includes crash-type days (like March 2020): the tails are wide"
            )

        if not decision.approved:
            verdict = Verdict.BLOCKED
            reasons = ["I can't place this: " + r.text for r in decision.reasons]
        else:
            intent = decision.intent
            r_money = float(f.risk_money) or 1.0
            ev_r = res.ev / r_money
            news = any("inside your time limit" in w for w in sim_warn)
            validated = ctx.strategy is not None and ctx.strategy.validated
            if (res.ev < 0 and res.p_target < be - 0.05) or f.realism > 3 or news:
                verdict = Verdict.WARN
                if res.ev < 0 and res.p_target < be - 0.05:
                    reasons.append(f"More likely to lose than win: {res.p_target:.0%} chance of the target first, "
                                   f"but you need {be:.0%} to break even after costs")  # fmt: skip
                if f.realism > 3:
                    reasons.append(
                        f"Very unlikely in this time: the target needs a move {f.realism:.1f}x bigger than usual"
                    )
                if news:
                    reasons.append("A major news release falls inside your time limit")
            elif validated and res.ev > 0 and res.p_target >= be + 0.05:
                verdict = Verdict.GO
                reasons.append(f"The odds favour this plan: {res.p_target:.0%} chance of the target vs {be:.0%} needed, "
                               f"from validated strategy '{ctx.strategy.strategy_id if ctx.strategy else ''}'")  # fmt: skip
            else:
                verdict = Verdict.CAUTION
                if abs(ev_r) <= 0.05:
                    reasons.append(
                        f"Roughly a coin flip after costs: {res.p_target:.0%} chance of the target vs {be:.0%} needed"
                    )
                if not validated:
                    reasons.append("No approved strategy backs this direction, so there is no proven edge")
                if 2 < f.realism <= 3:
                    reasons.append(
                        f"Needs an unusually large move ({f.realism:.1f}x the usual for this time)"
                    )
                if res.ev < 0 and abs(ev_r) > 0.05:
                    reasons.append(f"Expected result after costs is a small loss ({_d(res.ev)})")
            if f.resistance is not None:
                warnings.append(
                    f"The target is beyond a {'resistance' if f.side is Side.BUY else 'support'} level at {f.resistance}"
                )
        want_opt = (
            self.options.optimise
            if self.options.optimise is not None
            else verdict in (Verdict.WARN, Verdict.BLOCKED)
            and ctx.strategy is None  # its levels are the strategy's: other ones would not be applied
        )
        if want_opt:
            suggestions = self.optimise(req, ctx)
        return self._build(req, ctx, f, verdict, reasons, warnings, suggestions, sim_summary, intent)

    # ---------------------------------------------------------------- optimiser

    def optimise(self, req: TradePlanRequest, ctx: PlanContext) -> list[Suggestion]:
        """Try other stops, profit targets and time limits; keep the best 3 by expected value after costs
        among those the risk manager accepts with at least a 35% chance of reaching the target."""
        settings = self.risk.settings
        found: list[Suggestion] = []
        candidates: list[tuple[TradePlanRequest, float | None, str]] = []
        m: float | None
        for m in (1.0, 1.5, 2.0, 2.5):
            for k in (Decimal("0.1"), Decimal("0.25"), Decimal("0.5"), Decimal("0.75"), Decimal(1)):
                r = req.model_copy(
                    update={"target_profit": (req.target_profit * k).quantize(Decimal("0.01"))}
                )
                candidates.append((r, m, f"stop {m:g} x ATR, profit target {r.target_profit}"))
        for k2 in (0.5, 1.5):
            limit = timedelta(seconds=req.time_limit.total_seconds() * k2)
            if timedelta(minutes=10) <= limit <= timedelta(days=90):
                candidates.append(
                    (req.model_copy(update={"time_limit": limit}), None, f"time limit {_fmt_td(limit)}")
                )
        for r, m, label in candidates:
            fa = fill(r, ctx, settings, stop_atr=m)
            if fa.side is None or fa.lots <= 0 or fa.problems:
                continue
            dec = self.risk.evaluate(
                TradeRequest(
                    symbol=ctx.spec.symbol,
                    side=fa.side,
                    stop=fa.stop,
                    target=fa.target,
                    lots=fa.lots,
                    origin="planner",
                ),
                MarketContext(account=ctx.account, spec=ctx.spec, quote=ctx.quote, now=ctx.now),
            )
            if not dec.approved:
                continue
            res, _ = self._simulate(r, ctx, fa, self.options.optimiser_paths)
            if res.p_target < MIN_P_TARGET:
                continue
            found.append(Suggestion(text=f"Use {label}: {res.p_target:.0%} chance of the target, expected {_d(res.ev)}",
                                    p_target=res.p_target, ev=_d(res.ev), stop=fa.stop, target_profit=r.target_profit,
                                    time_limit=r.time_limit))  # fmt: skip
        found.sort(key=lambda s: s.ev, reverse=True)
        return found[:3]

    # ---------------------------------------------------------------- output

    def _build(self, req: TradePlanRequest, ctx: PlanContext, f: FilledPlan, verdict: Verdict, reasons: list[str],
               warnings: list[str], suggestions: list[Suggestion], sim: SimSummary | None,
               intent: OrderIntent | None) -> TradePlan:  # fmt: skip
        ccy = ctx.account.currency
        cap = req.capital
        explain = {
            "capital": f"The money you set aside for this trade: {cap} {ccy}. It is NOT the amount at risk.",
            "risk_money": f"If the stop is hit you lose about {f.risk_money:.2f} {ccy} "
            f"({(f.risk_money / cap if cap else ZERO):.2%} of your capital).",
            "reward_money": f"If the target is hit you gain about {f.reward_money - f.costs:.2f} {ccy} after costs.",
            "costs": f"Spread, commission, slippage and overnight fees for the round trip: about {f.costs:.2f} {ccy}.",
            "lots": f"{f.lots} lots is the largest size that keeps the loss at the stop within your risk limit (always rounded down).",
            "stop": f"Stop at {f.stop}: {f.stop_basis}. Price must not reach it if your idea is right.",
            "target": f"Target at {f.target}: "
            + (
                "the setup's own target, not the profit you typed."
                if req.target is not None
                else "the price that pays the profit you asked for, after costs."
            ),
            "margin": f"Margin {f.margin:.2f} {ccy}: money the broker holds while the trade is open. It is not a cost.",
            "realism": f"The target needs a move {f.realism:.1f}x the usual move over your time limit. "
            "Above 2 is unusual; above 3 is very unlikely.",
        }
        if sim is not None:
            explain |= {
                "p_target": f"In {sim.paths:,} simulated futures built from this market's real past moves, the target "
                f"came first {sim.p_target:.0%} of the time (between {sim.p_target_range[0]:.0%} and {sim.p_target_range[1]:.0%}).",
                "breakeven": f"You need to win at least {sim.breakeven:.0%} of trades like this to break even after costs.",
                "ev": f"Average result over all simulations: {sim.ev} {ccy}. Negative means it loses money on average.",
                "range": f"9 times out of 10 the result was between {sim.p5} and {sim.p95} {ccy}.",
            }
            if sim.base_rate is not None and sim.base_rate_range is not None:
                explain["base_rate"] = (
                    f"In this market's own history, moves like this reached the target first {sim.base_rate:.0%} "
                    f"of the time ({sim.base_rate_n} cases, likely between {sim.base_rate_range[0]:.0%} and "
                    f"{sim.base_rate_range[1]:.0%})."
                )
        return TradePlan(
            created_at=ctx.now, expires_at=ctx.now + PLAN_LIFETIME, request=req, symbol=ctx.spec.symbol, side=f.side,
            direction_reason=f.direction_reason, timeframe=f.timeframe.value, entry=f.entry, stop=f.stop,
            target=f.target, lots=f.lots, risk_money=f.risk_money, reward_money=f.reward_money, costs=f.costs,
            margin=f.margin, stop_basis=f.stop_basis, realism=f.realism, verdict=verdict, reasons=reasons[:5],
            warnings=warnings, suggestions=suggestions[:3], sim=sim, intent=intent, explain=explain,
        )  # fmt: skip


def stale_reason(plan: TradePlan, quote: Quote, now: datetime) -> str | None:
    """Plans expire after 2 minutes or once price has moved more than a quarter of the stop distance."""
    if now >= plan.expires_at:
        return "This plan is more than 2 minutes old: re-simulate"
    ref = quote.ask if plan.side is Side.BUY else quote.bid
    if plan.stop_distance > 0 and abs(ref - plan.entry) > plan.stop_distance / 4:
        return "Prices moved: re-simulate"
    return None


def confirmation_text(plan: TradePlan, currency: str) -> str:
    p = f"{plan.sim.p_target:.0%}" if plan.sim else "unknown"
    pct = plan.risk_money / plan.request.capital if plan.request.capital else ZERO
    return (
        f"{(plan.side or Side.BUY).value.upper()} {plan.lots} {plan.symbol}. If the stop is hit you lose about "
        f"{plan.risk_money:.2f} {currency} ({pct:.1%} of capital). The target pays about "
        f"{plan.reward_money - plan.costs:.2f} {currency} after costs. The bot's odds of reaching the target first: {p}."
    )


async def send(plan: TradePlan, connector: object, quote: Quote, now: datetime) -> OrderAck:
    """Paper or live (live goes through T17 later, which adds permissions and the audit trail)."""
    if plan.intent is None or plan.verdict is Verdict.BLOCKED:
        raise ValueError("this plan was not approved by the risk manager")
    why = stale_reason(plan, quote, now)
    if why:
        raise ValueError(why)
    place = getattr(connector, "place")  # noqa: B009
    ack: OrderAck = await place(plan.intent.model_copy(update={"comment": f"plan {plan.id[:8]}"}))
    return ack


def _fmt_td(td: timedelta) -> str:
    h = td.total_seconds() / 3600
    return f"{h / 24:g} days" if h >= 48 else f"{h:g} h" if h >= 1 else f"{td.total_seconds() / 60:g} min"


__all__ = [
    "Planner",
    "PlannerOptions",
    "Suggestion",
    "TradePlan",
    "Verdict",
    "confirmation_text",
    "send",
    "stale_reason",
]
