"""Fill in a trade plan from the user's four inputs (T28 steps 1-7): direction, timeframe, stop, size, target."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

import numpy as np
import pandas as pd

from app.analysis.indicators.functions import atr as atr_fn
from app.analysis.indicators.functions import ema, fractal_swings
from app.domain import (
    HARD_MAX_RISK_PER_TRADE,
    AccountState,
    Direction,
    FxConverter,
    Quote,
    Side,
    SymbolSpec,
    Timeframe,
    TradePlanRequest,
)
from app.domain.money import ZERO, floor_to_step, price_round
from app.domain.risk import RiskSettings
from app.domain.sizing import lots_for_risk, margin_required, value_per_price_unit
from app.news import EconomicEvent
from app.risk.costs import CostModel, round_trip_costs

from .montecarlo import F64


def timeframe_for(limit: timedelta) -> Timeframe:
    """≤ 2 h → M5; ≤ 1 day → M15; ≤ 5 days → H1; longer → H4."""
    if limit <= timedelta(hours=2):
        return Timeframe.M5
    if limit <= timedelta(days=1):
        return Timeframe.M15
    if limit <= timedelta(days=5):
        return Timeframe.H1
    return Timeframe.H4


@dataclass
class StrategyHint:
    """An approved strategy's active signal on this symbol (T12/T14). Only validated ones may give 'Go'."""

    strategy_id: str
    side: Side
    validated: bool
    p_win: float | None = None


@dataclass
class PlanContext:
    spec: SymbolSpec
    quote: Quote
    account: AccountState
    bars: pd.DataFrame  # execution timeframe, oldest first, closed bars only (T07 frame)
    now: datetime
    higher_bars: pd.DataFrame | None = None  # H4/D1 for the trend bias
    events: list[EconomicEvent] = field(default_factory=list)  # already filtered to this symbol
    strategy: StrategyHint | None = None
    funding_rate: Decimal | None = None  # perps, per funding interval
    fx: FxConverter | None = None
    costs: CostModel = field(default_factory=CostModel)


@dataclass
class FilledPlan:
    side: Side | None
    direction_reason: str
    timeframe: Timeframe
    n_steps: int
    entry: Decimal
    stop: Decimal
    target: Decimal
    lots: Decimal
    risk_money: Decimal
    risk_budget: Decimal
    reward_money: Decimal  # at the target, before costs
    costs: Decimal
    margin: Decimal
    atr: Decimal
    stop_basis: str
    realism: float  # target distance ÷ expected move over the time limit
    resistance: Decimal | None  # opposing level before the target
    notes: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # reasons the plan can't be built
    swap: Decimal = ZERO  # overnight fees inside ``costs``

    @property
    def stop_distance_atr(self) -> Decimal:
        return abs(self.entry - self.stop) / self.atr if self.atr > 0 else ZERO

    @property
    def target_distance_atr(self) -> Decimal:
        return abs(self.target - self.entry) / self.atr if self.atr > 0 else ZERO


def _arr(df: pd.DataFrame, col: str) -> F64:
    return np.asarray(df[col].to_numpy(dtype="float64"))


def trend_bias(df: pd.DataFrame | None) -> Side | None:
    """Higher-timeframe trend: close > EMA50 > EMA200 → buy; close < EMA50 < EMA200 → sell; else no bias."""
    if df is None or len(df) < 210:
        return None
    c = _arr(df, "close")
    e50, e200 = ema(c, 50)[-1], ema(c, 200)[-1]
    if c[-1] > e50 > e200:
        return Side.BUY
    if c[-1] < e50 < e200:
        return Side.SELL
    return None


def open_bar_times(spec: SymbolSpec, now: datetime, limit: timedelta, tf: Timeframe) -> pd.DatetimeIndex:
    """Open times of the bars the market is OPEN for inside [now, now + limit)."""
    from app.data.sessions import open_mask

    idx = pd.date_range(now, now + limit, freq=f"{tf.seconds}s", inclusive="left", tz="UTC")
    idx = idx.as_unit("ns")  # asi8 below is in nanoseconds
    if not len(idx):
        return idx
    return idx[open_mask(spec, idx)]


def closure_steps(times: pd.DatetimeIndex) -> list[int]:
    """Steps that follow a market closure of more than 6 hours (weekend gaps)."""
    if len(times) < 2:
        return []
    dt = np.diff(times.as_unit("ns").asi8) // 1_000_000_000
    return [int(i) + 1 for i in np.nonzero(dt > 6 * 3600)[0]]


def fill(
    req: TradePlanRequest, ctx: PlanContext, settings: RiskSettings, *, stop_atr: float | None = None
) -> FilledPlan:
    spec, q = ctx.spec, ctx.quote
    tf = timeframe_for(req.time_limit)
    n_steps = len(open_bar_times(spec, ctx.now, req.time_limit, tf))
    problems: list[str] = []
    notes: list[str] = []
    if n_steps < 2:
        problems.append(
            f"The market is closed for most of that time: only {n_steps} {tf.value} bar(s) left. Choose a longer time limit"
        )
    if req.capital > ctx.account.equity:
        problems.append(f"Capital {req.capital} is more than the account's equity ({ctx.account.equity:.2f})")

    # ---- direction
    side: Side | None
    if req.direction is Direction.BUY:
        side, why = Side.BUY, "You chose buy"
    elif req.direction is Direction.SELL:
        side, why = Side.SELL, "You chose sell"
    elif ctx.strategy is not None:
        side = ctx.strategy.side
        why = f"Strategy '{ctx.strategy.strategy_id}' has an active {side.value} signal"
    else:
        side = trend_bias(ctx.higher_bars)
        why = (
            f"The higher-timeframe trend points {'up' if side is Side.BUY else 'down'} (price vs its 50 and 200 averages)"
            if side
            else "No edge: direction is a coin flip. Choose buy or sell yourself"
        )
    if side is Side.SELL and not spec.can_short:
        problems.append("You can't sell what you don't own on a spot exchange")

    # ---- ATR and levels
    h, lo, c = _arr(ctx.bars, "high"), _arr(ctx.bars, "low"), _arr(ctx.bars, "close")
    atr_series = atr_fn(h, lo, c, 14)
    a = float(atr_series[-1]) if len(atr_series) and np.isfinite(atr_series[-1]) else 0.0
    atr_d = Decimal(str(a)).quantize(spec.tick_size) if a > 0 else spec.tick_size
    spread = q.spread
    entry = (q.ask if side is Side.BUY else q.bid) if side else q.ask
    sw = fractal_swings(h, lo, 2)
    swing_lows = sw["swing_low"][~np.isnan(sw["swing_low"])]
    swing_highs = sw["swing_high"][~np.isnan(sw["swing_high"])]
    buffer = max(Decimal(str(0.25 * a)), 3 * spread)
    stop = entry
    basis = "1.5 x ATR (no chart level close enough)"
    if side:
        levels = swing_lows if side is Side.BUY else swing_highs
        fe = float(entry)
        cand = (
            [x for x in levels[::-1] if (fe - x) * side.sign > 0 and 0.5 * a <= abs(fe - x) <= 3 * a]
            if a > 0
            else []
        )
        if req.stop is not None and stop_atr is None:
            if (entry - req.stop) * side.sign <= 0:
                problems.append(f"The stop {req.stop} is on the wrong side of the price for a {side.value}")
            stop = price_round(req.stop, spec.tick_size)
            basis = "the idea's own stop"
        elif stop_atr is not None:
            stop = price_round(entry - Decimal(str(stop_atr)) * atr_d * side.sign, spec.tick_size)
            basis = f"{stop_atr:g} x ATR"
        elif cand:
            lvl = Decimal(str(cand[0]))
            stop = price_round(lvl - buffer * side.sign, spec.tick_size)
            basis = f"beyond the nearest swing {'low' if side is Side.BUY else 'high'} at {price_round(lvl, spec.tick_size)}"
        else:
            stop = price_round(entry - Decimal("1.5") * atr_d * side.sign, spec.tick_size)

    # ---- size
    budget = req.max_risk if req.max_risk is not None else req.capital * settings.risk_per_trade
    cap = req.capital * HARD_MAX_RISK_PER_TRADE
    if budget > cap:
        notes.append(f"Risk lowered to the hard cap: {cap:.2f} (2% of capital)")
        budget = cap
    lots = ZERO
    risk_money = ZERO
    if side and stop != entry:
        sized = lots_for_risk(spec, budget, entry, stop, ctx.account.currency, ctx.fx)
        if sized.ok:
            lots, risk_money = sized.lots, sized.risk
            per_lot_margin = margin_required(spec, Decimal(1), entry, ctx.account.currency, ctx.fx)
            if per_lot_margin > 0:
                margin_cap = floor_to_step(
                    settings.max_margin_share * ctx.account.free_margin / per_lot_margin, spec.lot_step
                )
                if margin_cap < lots:
                    notes.append("Size reduced so margin stays under 30% of free margin")
                    lots = margin_cap
                    risk_money = risk_money * lots / sized.lots if sized.lots else ZERO
            if lots < spec.lot_min:
                problems.append("Margin is too small for even the minimum size")
                lots = ZERO
        else:
            problems.append(
                f"Even the smallest size ({spec.lot_min} lots) would risk {sized.min_lot_risk:.2f}, more than the "
                f"{budget:.2f} allowed. The stop is too far for this capital: try a cent/micro account or a smaller "
                "contract, or practise on paper"
            )

    # ---- target from the profit wanted
    target = entry
    reward_money = costs = margin = swap = ZERO
    realism = 0.0
    resistance: Decimal | None = None
    if side and lots > 0:
        vpu = value_per_price_unit(spec, lots, ctx.account.currency, ctx.fx)
        tc = round_trip_costs(spec, side, lots, entry, spread, ctx.account.currency, model=ctx.costs,
                              hold=req.time_limit, now=ctx.now, fx=ctx.fx)  # fmt: skip
        costs, swap = tc.total, tc.swap
        if req.target is not None and (req.target - entry) * side.sign > 0:
            target = price_round(req.target, spec.tick_size)
        else:
            if req.target is not None:
                problems.append(
                    f"The target {req.target} is on the wrong side of the price for a {side.value}"
                )
            dist = (req.target_profit + costs) / vpu
            target = price_round(entry + dist * side.sign, spec.tick_size)
            if (target - entry) * side.sign < dist:  # rounding must not fall short of the profit wanted
                target += spec.tick_size * side.sign
        reward_money = abs(target - entry) * vpu
        margin = margin_required(spec, lots, entry, ctx.account.currency, ctx.fx)
        rets = np.diff(np.log(c[-500:])) if len(c) > 2 else np.zeros(1)
        sigma_px = float(np.std(rets, ddof=1)) * float(entry) if len(rets) > 1 else 0.0
        expected = sigma_px * math.sqrt(max(n_steps, 1))
        realism = float(abs(target - entry)) / expected if expected > 0 else float("inf")
        opp = swing_highs if side is Side.BUY else swing_lows
        fe, ft = float(entry), float(target)
        between = [x for x in opp[::-1] if (x - fe) * side.sign > 0.5 * a and (ft - x) * side.sign > 0]
        if between:
            resistance = price_round(Decimal(str(between[0])), spec.tick_size)
        if target <= 0:
            problems.append(
                "The target would be below zero: the profit wanted is far too large for this risk"
            )
    return FilledPlan(
        side=side, direction_reason=why, timeframe=tf, n_steps=n_steps, entry=entry, stop=stop, target=target,
        lots=lots, risk_money=risk_money, risk_budget=budget, reward_money=reward_money, costs=costs, margin=margin,
        swap=swap,
        atr=atr_d, stop_basis=basis, realism=realism, resistance=resistance, notes=notes, problems=problems,
    )  # fmt: skip
