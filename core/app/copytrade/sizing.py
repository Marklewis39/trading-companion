"""How large a copied trade is (T19). Always rounded down; never rounded up to the smallest size."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum

from pydantic import Field

from app.domain import FxConverter, SymbolSpec, value_per_price_unit
from app.domain.base import DomainModel
from app.domain.money import ZERO, floor_to_step
from app.domain.sizing import lots_for_risk

MAX_PER_TRADER, MAX_TOTAL = Decimal("0.20"), Decimal("0.40")


class SizeMode(StrEnum):
    EQUITY = "equity_ratio"
    FIXED = "fixed"
    RISK = "risk"


class CopySettings(DomainModel):
    allocation: Decimal = Field(default=Decimal("0.05"), ge=Decimal("0.01"), le=MAX_PER_TRADER,
                                description="Share of the account that follows this trader")  # fmt: skip
    mode: SizeMode = SizeMode.EQUITY
    multiplier: Decimal = Field(default=Decimal(1), ge=Decimal("0.1"), le=2)
    fixed_lots: Decimal = Field(default=Decimal("0.01"), gt=0, le=100)
    risk: Decimal = Field(default=Decimal("0.01"), gt=0, le=Decimal("0.02"),
                          description="Risk-based: loss at the stop, as a share of the copied money")  # fmt: skip
    synthetic_stop_atr: Decimal = Field(default=Decimal(2), ge=Decimal("0.5"), le=5)
    max_worse_atr: Decimal = Field(default=Decimal("0.3"), ge=Decimal("0.05"), le=1)
    max_age: int = Field(default=30, ge=5, le=300, description="Seconds")
    copy_existing: bool = False
    max_drawdown: Decimal = Field(default=Decimal("0.15"), ge=Decimal("0.05"), le=Decimal("0.50"),
                                  description="Share of the copied money that may be lost before copying stops")  # fmt: skip


class NotCopied(Exception):
    """Why a trade is skipped, in plain language."""


def copy_lots(s: CopySettings, *, src_lots: Decimal, src_spec: SymbolSpec, src_equity: Decimal, src_ccy: str,
              dst_spec: SymbolSpec, allocated: Decimal, ccy: str, entry: Decimal, stop: Decimal, own_stop: bool,
              limit: Decimal, fx: FxConverter | None = None) -> tuple[Decimal, str]:  # fmt: skip
    """Lots to copy, and a note when the user's own risk limit made the trade smaller.

    ``allocated``: money following this trader now. ``own_stop``: the trader set the stop (it is not ours).
    ``limit``: the most this trade may lose under the user's risk settings."""
    if allocated <= 0:
        raise NotCopied("nothing is left of the money set aside for this trader")
    if s.mode is SizeMode.FIXED:
        want = s.fixed_lots
    elif s.mode is SizeMode.RISK and own_stop:
        per_lot = abs(entry - stop) * value_per_price_unit(dst_spec, Decimal(1), ccy, fx)
        want = s.risk * allocated / per_lot
    else:
        if src_equity <= 0:
            raise NotCopied("the trader's account size is not known")
        try:
            # money per price step of one lot, on both sides: this covers contract sizes and cent accounts
            per_src = value_per_price_unit(src_spec, Decimal(1), ccy, fx)
            per_dst = value_per_price_unit(dst_spec, Decimal(1), ccy, fx)
            if src_ccy != ccy:
                if fx is None:
                    raise ValueError("no rates")
                src_equity = fx.convert(src_equity, src_ccy, ccy)
        except (ValueError, KeyError) as e:
            raise NotCopied(f"there is no exchange rate between {src_ccy} and {ccy} yet") from e
        want = src_lots * per_src / per_dst * (allocated / src_equity) * s.multiplier
    lots = floor_to_step(min(want, dst_spec.lot_max), dst_spec.lot_step)
    if lots < dst_spec.lot_min:
        raise NotCopied(f"your share would be {want:.4f} lots, below the smallest size ({dst_spec.lot_min})")
    cap = lots_for_risk(dst_spec, limit, entry, stop, ccy, fx)
    if not cap.ok:
        raise NotCopied("even the smallest size would risk more than your limit for one trade")
    if cap.lots < lots:
        return cap.lots, f"made smaller ({lots} to {cap.lots} lots) to stay inside your risk limit"
    return lots, ""


def part_to_close(
    base: Decimal, left: Decimal, src_base: Decimal, src_now: Decimal, spec: SymbolSpec
) -> Decimal:
    """Lots to close so that the copy shrinks by the same share as the trader's position, rounded down.

    Measured from the original sizes each time, so rounding does not add up over several partial closes."""
    if src_base <= 0 or src_now >= src_base:
        return ZERO
    due = floor_to_step(base * (src_base - src_now) / src_base, spec.lot_step) - (base - left)
    if due < spec.lot_min or left - due < spec.lot_min:
        return ZERO
    return due
