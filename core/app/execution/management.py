"""Trade management on bar close (T17): trailing stops, partial take-profit, time stops.

Pure functions return actions; the engine sends them as REAL stop changes on the platform (never only
virtual), and only ever tightens a stop."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from app.domain import Position, Side, SymbolSpec
from app.domain.money import price_round


class Trail(StrEnum):
    NONE = "none"
    ATR = "atr"  # close − k·ATR
    CHANDELIER = "chandelier"  # highest high − k·ATR (lowest low + k·ATR for shorts)


@dataclass(frozen=True)
class ManagementRules:
    trail: Trail = Trail.NONE
    trail_atr: Decimal = Decimal(3)
    partial_at_r: Decimal | None = None  # e.g. 1 → take part of the profit at 1R
    partial_fraction: Decimal = Decimal("0.5")
    breakeven_after_partial: bool = True
    time_stop_bars: int | None = None  # exit if not in profit after N bars


@dataclass(frozen=True)
class BarState:
    close: Decimal
    highest_since_entry: Decimal
    lowest_since_entry: Decimal
    atr: Decimal
    bars_held: int


@dataclass(frozen=True)
class Action:
    kind: str  # "move_stop" | "set_target" | "partial_close" | "close"
    position_id: str
    stop: Decimal | None = None
    lots: Decimal | None = None
    reason: str = ""
    target: Decimal | None = None


def manage(p: Position, spec: SymbolSpec, b: BarState, rules: ManagementRules, *, initial_stop: Decimal,
           costs_per_lot_price: Decimal = Decimal(0), partial_done: bool = False) -> list[Action]:  # fmt: skip
    acts: list[Action] = []
    sign = p.side.sign
    risk = abs(p.open_price - initial_stop)
    profit_px = (b.close - p.open_price) * sign
    if rules.time_stop_bars is not None and b.bars_held >= rules.time_stop_bars and profit_px <= 0:
        return [Action("close", p.id, reason=f"Time stop: not in profit after {b.bars_held} bars")]
    if (
        rules.partial_at_r is not None
        and not partial_done
        and risk > 0
        and profit_px >= rules.partial_at_r * risk
    ):
        part = (p.lots * rules.partial_fraction / spec.lot_step).to_integral_value(
            rounding="ROUND_DOWN"
        ) * spec.lot_step
        if part >= spec.lot_min and p.lots - part >= spec.lot_min:
            acts.append(
                Action(
                    "partial_close",
                    p.id,
                    lots=part,
                    reason=f"Took {rules.partial_fraction:.0%} profit at {rules.partial_at_r}R",
                )
            )
            if rules.breakeven_after_partial:
                be = price_round(
                    p.open_price + costs_per_lot_price * sign + spec.tick_size * sign, spec.tick_size
                )
                acts.append(Action("move_stop", p.id, stop=be, reason="Stop moved to breakeven plus costs"))
    trail_stop: Decimal | None = None
    if rules.trail is Trail.ATR:
        trail_stop = b.close - rules.trail_atr * b.atr * sign
    elif rules.trail is Trail.CHANDELIER:
        anchor = b.highest_since_entry if p.side is Side.BUY else b.lowest_since_entry
        trail_stop = anchor - rules.trail_atr * b.atr * sign
    if trail_stop is not None:
        trail_stop = price_round(trail_stop, spec.tick_size)
        current = max((a.stop for a in acts if a.stop is not None), default=None, key=lambda x: x * sign)
        best = p.stop_loss if current is None else current
        if best is None or (trail_stop - best) * sign > 0:
            acts = [a for a in acts if a.kind != "move_stop"]
            acts.append(
                Action("move_stop", p.id, stop=trail_stop, reason=f"Trailing stop ({rules.trail.value})")
            )
    # never send a stop that is not tighter than the current one
    return [
        a
        for a in acts
        if a.kind != "move_stop"
        or p.stop_loss is None
        or (a.stop is not None and (a.stop - p.stop_loss) * sign > 0)
    ]
