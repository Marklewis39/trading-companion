"""The risk manager: sizes every position and has the final word on every new order (T16).

``RiskManager.evaluate(request, context)`` runs EVERY check and reports every failure in plain words, so
the user sees all the reasons at once ("spread too wide for this stop; daily trade limit reached").
Approved requests come back as an ``OrderIntent`` with the size already set. Sizes are only ever rounded
DOWN; the minimum lot is never forced when it would risk more than allowed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from pydantic import Field

from app.domain import (
    HARD_MAX_RISK_PER_TRADE,
    AccountState,
    AssetClass,
    FxConverter,
    OrderIntent,
    OrderType,
    Position,
    Quote,
    Side,
    SymbolSpec,
    TradingHours,
)
from app.domain.base import DomainModel
from app.domain.derivatives import liquidation_buffer_error
from app.domain.money import ZERO
from app.domain.risk import RiskSettings
from app.domain.sizing import lots_for_risk, lots_valid, margin_required, money_at_risk
from app.domain.validation import stops_error

from .correlation import Correlations, Exposure, combined_risk, correlated_group
from .costs import CostModel, breakeven_win_rate, round_trip_costs
from .ledger import PRACTICE, RiskLedger

EXOTIC = {
    "KES",
    "ZAR",
    "TRY",
    "MXN",
    "NGN",
    "HUF",
    "PLN",
    "SEK",
    "NOK",
    "DKK",
    "SGD",
    "HKD",
    "THB",
    "CZK",
    "RUB",
    "CNH",
}


class RejectCode(StrEnum):
    KILL_SWITCH = "kill_switch"
    HALTED = "drawdown_halt"
    TRADING_DISABLED = "trading_disabled"
    NO_STOP = "no_stop"
    BAD_STOPS = "bad_stops"
    STOP_TOO_TIGHT = "stop_too_tight"
    STOP_TOO_WIDE = "stop_too_wide"
    SPREAD_VS_STOP = "spread_vs_stop"
    SPREAD_WIDE = "spread_wide"
    REWARD_RISK = "reward_risk"
    COSTS = "costs_vs_reward"
    BELOW_MIN_LOT = "below_min_lot"
    SIZE_OVER_RISK = "size_over_risk"
    BAD_VOLUME = "bad_volume"
    HEAT = "portfolio_heat"
    CORRELATED_HEAT = "correlated_heat"
    DAILY_LOSS = "daily_loss_lock"
    WEEKLY_LOSS = "weekly_loss_lock"
    MAX_POSITIONS = "max_positions"
    MAX_TRADES = "max_trades_per_day"
    MAX_LOSSES = "max_losses_per_day"
    COOLDOWN = "cooldown"
    AVERAGING_DOWN = "averaging_down"
    MARGIN = "margin"
    LIQUIDATION = "liquidation"
    NEWS = "news"
    NO_SHORT = "no_short"


class RejectReason(DomainModel):
    code: RejectCode
    text: str
    values: dict[str, str] = Field(default_factory=dict)


class TradeRequest(DomainModel):
    """A trade idea from a strategy, the Trade Planner, copy trading or the user's own click."""

    symbol: str
    side: Side
    stop: Decimal | None = Field(default=None, gt=0)
    target: Decimal | None = Field(default=None, gt=0)
    entry: Decimal | None = Field(default=None, gt=0, description="None = market order")
    order_type: OrderType = OrderType.MARKET
    lots: Decimal | None = Field(default=None, gt=0, description="User's own size (still checked)")
    origin: str = "manual"
    strategy_id: str | None = None
    quality: Decimal = Field(default=Decimal(1), gt=0, description="Stage B setup-quality multiplier")
    stage_b: bool = False  # strategy passed validation and live incubation (T14)
    expected_hold: timedelta | None = None
    leverage: Decimal | None = Field(default=None, gt=0, description="Perpetuals")
    atr: Decimal | None = Field(default=None, gt=0, description="ATR(14) on the signal timeframe")
    wide_stop_ok: bool = False  # strategy declares stops wider than 5 x ATR
    p_win: float | None = Field(default=None, ge=0, le=1, description="T27: stated chance of a net win")
    p_win_by: str | None = None  # T27: the strategy whose model stated it (checked live against results)
    p_target: float | None = Field(default=None, ge=0, le=1, description="Planner odds of the target first")


class RiskDecision(DomainModel):
    approved: bool
    intent: OrderIntent | None = None
    reasons: list[RejectReason] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    alternatives: list[str] = Field(default_factory=list)
    lots: Decimal = ZERO
    risk_money: Decimal = ZERO
    risk_pct: Decimal = ZERO
    risk_budget: Decimal = ZERO
    reward_money: Decimal = ZERO
    costs: Decimal = ZERO
    reward_risk: Decimal | None = None
    breakeven_win_rate: Decimal | None = None

    @property
    def summary(self) -> str:
        if self.approved:
            return f"OK: {self.lots} lots, risking {self.risk_money:.2f} ({self.risk_pct:.2%})"
        return "Skipped: " + "; ".join(r.text for r in self.reasons)


class NewsGate(Protocol):
    """``app.news.EventRiskFilter`` satisfies this."""

    def is_blocked(
        self, symbol: str, t: datetime, *, strategy_id: str | None = None, spread: Decimal | None = None
    ) -> _Block: ...


class _Block(Protocol):
    @property
    def blocked(self) -> bool: ...
    @property
    def reason(self) -> str: ...


@dataclass
class MarketContext:
    account: AccountState
    spec: SymbolSpec
    quote: Quote
    now: datetime
    positions: Sequence[Position] = ()
    specs: Mapping[str, SymbolSpec] = field(default_factory=dict)  # for open positions
    quotes: Mapping[str, Quote] = field(default_factory=dict)  # for open positions
    spread_median: Decimal | None = None


def _pct(x: Decimal) -> str:
    return f"{x:.2%}"


@dataclass
class RiskManager:
    ledger: RiskLedger
    correlations: Correlations = field(default_factory=Correlations)
    costs: CostModel = field(default_factory=CostModel)
    news: NewsGate | None = None
    fx: FxConverter | None = None
    cap: Decimal | None = None  # T26: the first real-money trades stay small, whatever the settings say

    @property
    def settings(self) -> RiskSettings:
        return self.ledger.settings

    # ---------------------------------------------------------------- helpers

    def risk_fraction(self, req: TradeRequest) -> Decimal:
        """Risk per trade after the loss-streak step-down and (Stage B only) quality scaling; capped at 2%."""
        s = self.settings
        r = s.risk_per_trade
        if self.ledger.state.consecutive_losses >= s.step_down_after_losses:
            r /= 2
        if req.stage_b:
            q = min(max(req.quality, Decimal("0.5")), s.max_quality_multiplier)
            r *= q
        return min(r, HARD_MAX_RISK_PER_TRADE, *([self.cap] if self.cap is not None else []))

    def position_risk(self, p: Position, ctx: MarketContext) -> Decimal:
        """Money still at risk on an open position: open price to stop (0 once the stop is at breakeven or
        better). No stop or unknown contract: counted at the 2% hard cap."""
        spec = ctx.specs.get(p.symbol) or (ctx.spec if p.symbol == ctx.spec.symbol else None)
        cap = ctx.account.equity * HARD_MAX_RISK_PER_TRADE
        if spec is None or p.stop_loss is None:
            return cap
        losing = (p.open_price - p.stop_loss) * p.side.sign
        if losing <= 0:
            return ZERO
        return money_at_risk(spec, p.lots, p.open_price, p.stop_loss, ctx.account.currency, self.fx)

    # ---------------------------------------------------------------- the decision

    def evaluate(self, req: TradeRequest, ctx: MarketContext) -> RiskDecision:
        with self.ledger.book(ctx.account.account_id):
            return self._evaluate(req, ctx)

    def _evaluate(self, req: TradeRequest, ctx: MarketContext) -> RiskDecision:
        s = self.settings
        acct, spec, q = ctx.account, ctx.spec, ctx.quote
        self.ledger.roll(ctx.now, acct.equity)
        st = self.ledger.state
        reasons: list[RejectReason] = []
        warnings: list[str] = []
        alternatives: list[str] = []

        def no(code: RejectCode, text: str, **values: object) -> None:
            reasons.append(RejectReason(code=code, text=text, values={k: str(v) for k, v in values.items()}))

        # -------- account state
        if st.kill_switch:
            no(RejectCode.KILL_SWITCH, "The kill switch is on: no new trades until you turn it off")
        if st.halted:
            no(RejectCode.HALTED, f"Live trading is paused for review: {st.halt_reason}")
        if not acct.trade_allowed:
            no(RejectCode.TRADING_DISABLED, "The broker does not allow trading on this account right now")
        dd = self.ledger.drawdown_pct(acct.equity)
        if dd >= s.max_drawdown_halt and not st.halted:
            reason = f"the account is {_pct(dd)} below its peak (limit {_pct(s.max_drawdown_halt)})"
            self.ledger.halt(reason)
            no(RejectCode.HALTED, f"Live trading paused: {reason}. Review your results before continuing")
        day = self.ledger.day_pnl_pct(acct.equity)
        if day <= -s.daily_loss_lock:
            no(
                RejectCode.DAILY_LOSS,
                f"Daily loss limit reached ({_pct(-day)} down today): no new trades until tomorrow",
            )
        week = self.ledger.week_pnl_pct(acct.equity)
        if week <= -s.weekly_loss_lock:
            no(RejectCode.WEEKLY_LOSS, f"Weekly loss limit reached ({_pct(-week)} down this week)")
        if len(ctx.positions) >= s.max_open_positions:
            no(
                RejectCode.MAX_POSITIONS,
                f"Already {len(ctx.positions)} open trades (limit {s.max_open_positions})",
            )
        if st.trades_today >= s.max_trades_per_day:
            no(
                RejectCode.MAX_TRADES,
                f"Already {st.trades_today} trades today (limit {s.max_trades_per_day})",
            )
        if st.losses_today >= s.max_losses_per_day:
            no(
                RejectCode.MAX_LOSSES,
                f"{st.losses_today} losing trades today (limit {s.max_losses_per_day}): stop for today",
            )
        if st.consecutive_losses >= s.cooldown_after_losses and st.last_loss_at is not None:
            until = st.last_loss_at + timedelta(minutes=s.cooldown_minutes)
            if ctx.now < until:
                mins = max(1, int((until - ctx.now).total_seconds() // 60))
                no(RejectCode.COOLDOWN, f"{st.consecutive_losses} losses in a row: take a {mins} min break")
        if req.side is Side.SELL and not spec.can_short:
            no(RejectCode.NO_SHORT, "You can't sell what you don't own on a spot exchange")

        # -------- prices and stops
        entry = req.entry if req.entry is not None else (q.ask if req.side is Side.BUY else q.bid)
        spread = q.spread
        stop = req.stop
        dist = abs(entry - stop) if stop is not None else None
        if stop is None:
            if s.require_stops:
                no(RejectCode.NO_STOP, "Every trade needs a stop loss")
        else:
            err = stops_error(spec, req.side, entry, stop, req.target)
            if err:
                no(RejectCode.BAD_STOPS, err[0].upper() + err[1:])
        if dist is not None and dist > 0:
            pct = dist / entry
            max_pct = (
                s.max_stop_pct_crypto
                if spec.asset_class in (AssetClass.CRYPTO_SPOT, AssetClass.CRYPTO_PERP)
                else s.max_stop_pct
            )
            min_dist = max(s.min_stop_pips * spec.pip_size, s.min_stop_spreads * spread)
            if pct < s.min_stop_pct or dist < min_dist:
                no(RejectCode.STOP_TOO_TIGHT, f"Stop is too close ({dist} away): the spread or normal noise could hit it",
                   min_distance=max(min_dist, entry * s.min_stop_pct))  # fmt: skip
            elif pct > max_pct:
                no(
                    RejectCode.STOP_TOO_WIDE,
                    f"Stop is {_pct(pct)} away from price (limit {_pct(max_pct)}): check the levels",
                )
            if req.atr is not None:
                if dist < s.min_stop_atr * req.atr:
                    no(
                        RejectCode.STOP_TOO_TIGHT,
                        f"Stop is inside normal price noise ({dist} < {s.min_stop_atr} x ATR {req.atr})",
                    )
                elif dist > s.max_stop_atr * req.atr and not req.wide_stop_ok:
                    no(
                        RejectCode.STOP_TOO_WIDE,
                        f"Stop is unusually far ({dist} > {s.max_stop_atr} x ATR {req.atr})",
                    )
            if spread > s.max_spread_to_stop * dist:
                no(
                    RejectCode.SPREAD_VS_STOP,
                    f"Spread is too wide for this stop ({_pct(spread / dist)} of it, limit {_pct(s.max_spread_to_stop)})",
                )
        if (
            ctx.spread_median is not None
            and ctx.spread_median > 0
            and spread > s.spread_backstop_multiple * ctx.spread_median
        ):
            no(
                RejectCode.SPREAD_WIDE,
                f"Spread {spread} is more than {s.spread_backstop_multiple}x the usual {ctx.spread_median}",
            )

        reward_dist = abs(req.target - entry) if req.target is not None else None
        rr = (reward_dist / dist) if reward_dist is not None and dist else None
        if rr is not None and rr < s.min_reward_risk:
            no(RejectCode.REWARD_RISK, f"Target is only {rr:.2f}x the risk (minimum {s.min_reward_risk})")

        # -------- size
        r = self.risk_fraction(req)
        budget = acct.equity * r
        lots = ZERO
        risk_money = ZERO
        if dist is not None and dist > 0:
            sized = lots_for_risk(spec, budget, entry, stop or entry, acct.currency, self.fx)
            if req.lots is not None:
                lots = req.lots
                if not lots_valid(spec, lots):
                    no(
                        RejectCode.BAD_VOLUME,
                        f"{lots} lots is not a valid size (min {spec.lot_min}, step {spec.lot_step})",
                    )
                risk_money = money_at_risk(spec, lots, entry, stop or entry, acct.currency, self.fx)
                if risk_money > budget:
                    no(RejectCode.SIZE_OVER_RISK, f"{lots} lots would risk {risk_money:.2f} ({_pct(risk_money / acct.equity)}); "
                       f"the limit is {budget:.2f} ({_pct(r)}). Largest allowed size: {sized.lots}")  # fmt: skip
            elif not sized.ok:
                if sized.reason == "below_min_lot":
                    no(RejectCode.BELOW_MIN_LOT,
                       f"Even the smallest size ({spec.lot_min} lots) would risk {sized.min_lot_risk:.2f}, more than your "
                       f"{_pct(r)} limit ({budget:.2f}). The stop is too far for this account size",
                       min_lot_risk=sized.min_lot_risk)  # fmt: skip
                    alternatives += [
                        "Use a closer stop at a real chart level (if one exists)",
                        "Use a cent or micro account, or a smaller contract of this market",
                        "Skip this trade, or practise it on paper",
                    ]
            else:
                lots, risk_money = sized.lots, sized.risk

        # -------- costs
        cost_lots = lots if lots > 0 else spec.lot_min
        costs = round_trip_costs(spec, req.side, cost_lots, entry, spread, acct.currency, model=self.costs,
                                 hold=req.expected_hold, now=ctx.now, fx=self.fx).total  # fmt: skip
        reward_money = ZERO
        be: Decimal | None = None
        if reward_dist is not None and dist:
            reward_money = money_at_risk(spec, cost_lots, entry, req.target or entry, acct.currency, self.fx)
            risk_at = money_at_risk(spec, cost_lots, entry, stop or entry, acct.currency, self.fx)
            be = breakeven_win_rate(risk_at, reward_money, costs)
            if reward_money > 0 and costs > s.max_cost_to_reward * reward_money:
                no(
                    RejectCode.COSTS,
                    f"Costs would eat {_pct(costs / reward_money)} of the profit target (limit {_pct(s.max_cost_to_reward)})",
                )
        if lots > 0:
            reward_money = reward_money * lots / cost_lots
            costs = costs if cost_lots == lots else costs * lots / cost_lots

        # -------- portfolio
        if lots > 0:
            open_risks = [self.position_risk(p, ctx) for p in ctx.positions]
            heat = sum(open_risks, ZERO) + risk_money
            if heat > acct.equity * s.max_portfolio_heat:
                no(
                    RejectCode.HEAT,
                    f"Total risk across open trades would be {_pct(heat / acct.equity)} (limit {_pct(s.max_portfolio_heat)})",
                )
            group = correlated_group(
                spec.symbol, [p.symbol for p in ctx.positions], self.correlations, s.correlation_threshold
            )
            if group:
                items = [
                    Exposure(p.symbol, rk, p.side.sign)
                    for p, rk in zip(ctx.positions, open_risks, strict=True)
                    if p.symbol in group
                ]
                items.append(Exposure(spec.symbol, risk_money, req.side.sign))
                comb = combined_risk(items, self.correlations)
                if comb > acct.equity * s.max_cluster_heat:
                    names = ", ".join(sorted({p for p in group}))
                    no(RejectCode.CORRELATED_HEAT, f"This moves together with your open {names}: combined risk "
                       f"{_pct(comb / acct.equity)} (limit {_pct(s.max_cluster_heat)})")  # fmt: skip
            for p in ctx.positions:
                if p.symbol == spec.symbol and p.side is req.side:
                    pq = ctx.quotes.get(p.symbol, q)
                    now_px = pq.bid if p.side is Side.BUY else pq.ask
                    if (now_px - p.open_price) * p.side.sign < 0:
                        no(
                            RejectCode.AVERAGING_DOWN,
                            "Adding to a losing trade (averaging down) is not allowed",
                        )
                        break
            need = margin_required(spec, lots, entry, acct.currency, self.fx)
            if spec.asset_class is AssetClass.CRYPTO_PERP and req.leverage:
                need = lots * spec.contract_size * entry / req.leverage
            if spec.asset_class is AssetClass.CRYPTO_SPOT:
                if need > acct.free_margin:
                    no(
                        RejectCode.MARGIN,
                        f"This costs {need:.2f} but only {acct.free_margin:.2f} is available",
                    )
            elif need > s.max_margin_share * acct.free_margin:
                no(
                    RejectCode.MARGIN,
                    f"Margin needed {need:.2f} is more than {_pct(s.max_margin_share)} of your free margin ({acct.free_margin:.2f})",
                )
            new_used = acct.margin_used + need
            if (
                spec.asset_class is not AssetClass.CRYPTO_SPOT
                and new_used > 0
                and acct.equity / new_used * 100 < s.min_margin_level_pct
            ):
                no(
                    RejectCode.MARGIN,
                    f"Margin level would fall to {acct.equity / new_used * 100:.0f}% (minimum {s.min_margin_level_pct}%)",
                )
        if spec.asset_class is AssetClass.CRYPTO_PERP and stop is not None:
            lev = req.leverage or (1 / spec.margin_rate)
            err = liquidation_buffer_error(req.side, entry, stop, lev)
            if err:
                no(RejectCode.LIQUIDATION, err)

        # -------- news and warnings
        if self.news is not None:
            blk = self.news.is_blocked(spec.symbol, ctx.now, strategy_id=req.strategy_id, spread=spread)
            if blk.blocked:
                no(RejectCode.NEWS, blk.reason)
        if spec.asset_class is AssetClass.FX and ({spec.base, spec.quote} & EXOTIC):
            warnings.append(
                f"{spec.symbol} is an exotic pair: spreads and overnight costs are much higher than usual"
            )
        if (
            spec.trading_hours is not TradingHours.ALWAYS
            and req.expected_hold is not None
            and req.expected_hold > timedelta(days=2)
        ):
            warnings.append("This trade may be held over a weekend, when prices can jump past your stop")
        if st.consecutive_losses >= s.step_down_after_losses:
            warnings.append(
                f"Risk halved to {_pct(r)} after {st.consecutive_losses} losses in a row (back to normal after a win)"
            )
        if acct.is_cent:
            warnings.append(
                "Cent account: amounts are shown in cents by the broker; limits use the real value"
            )

        approved = not reasons and lots > 0
        intent = None
        if approved:
            intent = OrderIntent(
                symbol=spec.symbol,
                side=req.side,
                type=req.order_type,
                lots=lots,
                price=None if req.order_type is OrderType.MARKET else entry,
                stop_loss=stop,
                take_profit=req.target,
                origin=req.strategy_id or req.origin,
            )
        return RiskDecision(
            approved=approved,
            intent=intent,
            reasons=reasons,
            warnings=warnings,
            alternatives=alternatives,
            lots=lots,
            risk_money=risk_money,
            risk_pct=risk_money / acct.equity if acct.equity > 0 else ZERO,
            risk_budget=budget,
            reward_money=reward_money,
            costs=costs,
            reward_risk=rr,
            breakeven_win_rate=be,
        )

    def record_opened(self, now: datetime, *, account_id: str = PRACTICE) -> None:
        with self.ledger.book(account_id):
            self.ledger.on_trade_opened(now)

    def record_closed(self, net_pnl: Decimal, now: datetime, r_multiple: Decimal | None = None, *,
                      account_id: str = PRACTICE) -> bool:  # fmt: skip
        with self.ledger.book(account_id):
            return self.ledger.on_trade_closed(net_pnl, now, r_multiple)
