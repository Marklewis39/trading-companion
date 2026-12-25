"""Order checks shared by every connector, so users get the same plain message everywhere."""

from __future__ import annotations

from decimal import Decimal

from .market import Quote
from .symbols import SymbolSpec
from .trading import OrderType, Side


def stops_error(
    spec: SymbolSpec, side: Side, ref: Decimal, sl: Decimal | None, tp: Decimal | None
) -> str | None:
    """Stop must be on the losing side and target on the winning side, at least ``stops_level`` away."""
    gap = spec.point * spec.stops_level_points
    if side is Side.BUY:
        if sl is not None and (sl >= ref or ref - sl < gap):
            return f"stop loss {sl} must be below {ref} (min distance {gap})"
        if tp is not None and (tp <= ref or tp - ref < gap):
            return f"take profit {tp} must be above {ref} (min distance {gap})"
    else:
        if sl is not None and (sl <= ref or sl - ref < gap):
            return f"stop loss {sl} must be above {ref} (min distance {gap})"
        if tp is not None and (tp >= ref or ref - tp < gap):
            return f"take profit {tp} must be below {ref} (min distance {gap})"
    return None


def frozen_error(spec: SymbolSpec, price: Decimal, sl: Decimal | None, tp: Decimal | None) -> str | None:
    """Brokers refuse changes while the price is this close to the stop or target the trade already has."""
    gap = spec.point * spec.freeze_level_points
    for name, level in (("stop loss", sl), ("take profit", tp)):
        if level is not None and abs(price - level) < gap:
            return (
                f"the price {price} is too close to the {name} {level} to change this trade now (needs {gap})"
            )
    return None


def pending_price_error(side: Side, kind: OrderType, price: Decimal, q: Quote) -> str | None:
    if side is Side.BUY and kind is OrderType.LIMIT and price >= q.ask:
        return "a buy limit must be below the current ask; use a market order instead"
    if side is Side.BUY and kind is OrderType.STOP and price <= q.ask:
        return "a buy stop must be above the current ask"
    if side is Side.SELL and kind is OrderType.LIMIT and price <= q.bid:
        return "a sell limit must be above the current bid; use a market order instead"
    if side is Side.SELL and kind is OrderType.STOP and price >= q.bid:
        return "a sell stop must be below the current bid"
    return None
