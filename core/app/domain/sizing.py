"""Lot, money and margin arithmetic. Pure functions; the most tested code in the project.

Conventions:
- ``value_per_price_unit`` = money gained/lost per 1.0 move in price for ``lots`` lots.
- Results are in ``account_ccy``; conversion uses an ``FxConverter`` only when currencies differ.
- Sizing rounds DOWN and never returns a size below the broker minimum: it reports why instead.
"""

from __future__ import annotations

from decimal import Decimal

from .base import DomainModel
from .money import ZERO, FxConverter, floor_to_step
from .symbols import SwapMode, SymbolSpec
from .trading import Side


def _convert(amount: Decimal, from_ccy: str, to_ccy: str, fx: FxConverter | None) -> Decimal:
    if from_ccy == to_ccy:
        return amount
    if fx is None:
        raise ValueError(f"need an FX converter for {from_ccy}->{to_ccy}")
    return fx.convert(amount, from_ccy, to_ccy)


def value_per_price_unit(
    spec: SymbolSpec, lots: Decimal, account_ccy: str, fx: FxConverter | None = None
) -> Decimal:
    raw = spec.tick_value / spec.tick_size * lots
    return _convert(raw, spec.tick_value_ccy, account_ccy, fx)


def swap_per_night(
    spec: SymbolSpec, side: Side, lots: Decimal, account_ccy: str, fx: FxConverter | None = None
) -> Decimal:
    """Overnight money for one night in the account currency (negative = the trader pays)."""
    rate = spec.swap_long if side is Side.BUY else spec.swap_short
    if spec.swap_mode is SwapMode.NONE or not rate:
        return ZERO
    if spec.swap_mode is SwapMode.MONEY:
        return _convert(rate * lots, spec.swap_ccy or spec.tick_value_ccy, account_ccy, fx)
    return rate * spec.point * value_per_price_unit(spec, lots, account_ccy, fx)


def money_at_risk(
    spec: SymbolSpec,
    lots: Decimal,
    entry: Decimal,
    stop: Decimal,
    account_ccy: str,
    fx: FxConverter | None = None,
) -> Decimal:
    """Money lost if price moves from ``entry`` to ``stop`` (costs excluded)."""
    return abs(entry - stop) * value_per_price_unit(spec, lots, account_ccy, fx)


def price_pnl(
    spec: SymbolSpec,
    side: Side,
    lots: Decimal,
    open_price: Decimal,
    close_price: Decimal,
    account_ccy: str,
    fx: FxConverter | None = None,
) -> Decimal:
    """Realised price P&L of closing ``lots`` (positive = profit)."""
    return (close_price - open_price) * side.sign * value_per_price_unit(spec, lots, account_ccy, fx)


def margin_required(
    spec: SymbolSpec,
    lots: Decimal,
    price: Decimal,
    account_ccy: str,
    fx: FxConverter | None = None,
) -> Decimal:
    """Initial margin: notional x margin_rate, converted from the quote currency."""
    notional_quote = lots * spec.contract_size * price
    return _convert(notional_quote * spec.margin_rate, spec.quote, account_ccy, fx)


class SizingResult(DomainModel):
    lots: Decimal
    risk: Decimal  # money at risk at ``lots`` (0 when rejected)
    ok: bool
    reason: str = ""
    min_lot_risk: Decimal = ZERO  # money the broker's minimum lot would risk (for explanations)


def lots_for_risk(
    spec: SymbolSpec,
    risk_money: Decimal,
    entry: Decimal,
    stop: Decimal,
    account_ccy: str,
    fx: FxConverter | None = None,
) -> SizingResult:
    """Largest lot size whose stop-out loss does not exceed ``risk_money``.

    Never rounds up to the minimum lot; if the minimum lot would risk more, the result is
    ``ok=False`` with reason ``below_min_lot`` (small-account mode explains this to the user).
    """
    if entry == stop:
        return SizingResult(lots=ZERO, risk=ZERO, ok=False, reason="zero_stop_distance")
    if risk_money <= 0:
        return SizingResult(lots=ZERO, risk=ZERO, ok=False, reason="no_risk_budget")
    per_lot = money_at_risk(spec, Decimal(1), entry, stop, account_ccy, fx)
    min_lot_risk = per_lot * spec.lot_min
    lots = floor_to_step(min(risk_money / per_lot, spec.lot_max), spec.lot_step)
    if lots < spec.lot_min:
        return SizingResult(lots=ZERO, risk=ZERO, ok=False, reason="below_min_lot", min_lot_risk=min_lot_risk)
    return SizingResult(lots=lots, risk=per_lot * lots, ok=True, min_lot_risk=min_lot_risk)


def lots_valid(spec: SymbolSpec, lots: Decimal) -> bool:
    """True when ``lots`` is within [min, max] and on the volume step grid."""
    if lots < spec.lot_min or lots > spec.lot_max:
        return False
    return (lots / spec.lot_step) == (lots / spec.lot_step).to_integral_value()
