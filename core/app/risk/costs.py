"""Trading costs in account currency, and what they do to the break-even win rate."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from app.domain import FxConverter, SymbolSpec
from app.domain.market_hours import rollovers_between, swap_multiplier
from app.domain.money import ZERO
from app.domain.sizing import value_per_price_unit
from app.domain.symbols import SwapMode
from app.domain.trading import Side


@dataclass(frozen=True)
class CostModel:
    commission_per_lot_round_trip: Decimal = ZERO  # account currency (MT5 raw-spread accounts)
    expected_slippage_ticks: Decimal = Decimal(1)  # market orders, per side


@dataclass(frozen=True)
class TradeCosts:
    spread: Decimal
    commission: Decimal
    slippage: Decimal
    swap: Decimal  # positive = paid

    @property
    def total(self) -> Decimal:
        return self.spread + self.commission + self.slippage + self.swap


def round_trip_costs(
    spec: SymbolSpec,
    side: Side,
    lots: Decimal,
    price: Decimal,
    spread: Decimal,
    account_ccy: str,
    *,
    model: CostModel | None = None,
    hold: timedelta | None = None,
    now: datetime | None = None,
    fx: FxConverter | None = None,
) -> TradeCosts:
    """Spread paid once, commission (fixed per lot or exchange taker fee ×2), slippage both sides, and swap
    when the expected holding time crosses a rollover."""
    m = model or CostModel()
    vpu = value_per_price_unit(spec, lots, account_ccy, fx)
    spread_cost = spread * vpu
    if spec.taker_fee is not None:
        # linear contracts: notional in account currency = price x (money per 1.0 price move)
        commission = 2 * spec.taker_fee * price * vpu
    else:
        commission = m.commission_per_lot_round_trip * lots
    slippage = 2 * m.expected_slippage_ticks * spec.tick_size * vpu
    swap = ZERO
    if hold is not None and now is not None and spec.swap_mode is SwapMode.MONEY:
        per_night = spec.swap_long if side is Side.BUY else spec.swap_short
        nights = sum(swap_multiplier(r, spec.swap_triple_weekday) for r in rollovers_between(now, now + hold))
        swap = (
            -per_night * lots * nights
        )  # broker swap is signed from the trader's view; cost is the negative
    return TradeCosts(spread=spread_cost, commission=commission, slippage=slippage, swap=max(swap, ZERO))


def breakeven_win_rate(risk: Decimal, reward: Decimal, costs: Decimal) -> Decimal:
    """``1 / (1 + R_net)`` where R_net = (reward − costs) / (risk + costs)."""
    if risk + costs <= 0:
        return Decimal(1)
    r_net = (reward - costs) / (risk + costs)
    if r_net <= 0:
        return Decimal(1)
    return 1 / (1 + r_net)
