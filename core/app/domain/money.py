"""Money, price and identifier helpers.

Rules (see docs/tasks/T01):
- Money and prices are ``Decimal`` at every boundary; never ``float``.
- Rounding of *size* always goes DOWN (never increases risk).
- Prices are rounded to the symbol's tick size.
"""

from __future__ import annotations

import os
import time
import uuid
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Decimal, getcontext
from typing import Protocol

getcontext().prec = 28

ZERO = Decimal(0)
ONE = Decimal(1)


def D(value: Decimal | int | str | float) -> Decimal:
    """Convert to Decimal safely. Floats go through ``repr`` so 0.1 becomes Decimal('0.1')."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        return Decimal(repr(value))
    return Decimal(value)


def price_round(price: Decimal, tick_size: Decimal) -> Decimal:
    """Round a price to the nearest valid tick (banker's rounding on exact halves)."""
    if tick_size <= 0:
        raise ValueError("tick_size must be positive")
    ticks = (price / tick_size).quantize(ONE, rounding=ROUND_HALF_EVEN)
    return (ticks * tick_size).quantize(tick_size)


def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    """Round DOWN to a multiple of ``step`` (used for lot sizes so risk can only shrink)."""
    if step <= 0:
        raise ValueError("step must be positive")
    if value <= 0:
        return ZERO
    steps = (value / step).to_integral_value(rounding=ROUND_DOWN)
    return (steps * step).quantize(step)


class FxConverter(Protocol):
    """Converts an amount between currencies at the current rate."""

    def convert(self, amount: Decimal, from_ccy: str, to_ccy: str) -> Decimal: ...


class StaticFxConverter:
    """Converter backed by a fixed table of rates, e.g. ``{("USD", "JPY"): Decimal("150")}``.

    Inverse and identity rates are derived automatically. Used in tests and the paper broker;
    live connectors provide converters fed by current quotes.
    """

    def __init__(self, rates: dict[tuple[str, str], Decimal] | None = None) -> None:
        self._rates: dict[tuple[str, str], Decimal] = {}
        for (a, b), r in (rates or {}).items():
            self.set_rate(a, b, r)

    def set_rate(self, from_ccy: str, to_ccy: str, rate: Decimal) -> None:
        if rate <= 0:
            raise ValueError("rate must be positive")
        self._rates[(from_ccy, to_ccy)] = rate
        self._rates[(to_ccy, from_ccy)] = ONE / rate

    def convert(self, amount: Decimal, from_ccy: str, to_ccy: str) -> Decimal:
        if from_ccy == to_ccy:
            return amount
        try:
            return amount * self._rates[(from_ccy, to_ccy)]
        except KeyError:
            raise KeyError(f"No FX rate for {from_ccy}->{to_ccy}") from None


def uuid7() -> uuid.UUID:
    """Time-ordered UUID (RFC 9562 version 7); used as ``client_order_id`` for idempotency."""
    ms = time.time_ns() // 1_000_000
    rand = int.from_bytes(os.urandom(10), "big")
    value = (ms & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76  # version
    value |= ((rand >> 62) & 0xFFF) << 64  # rand_a (12 bits)
    value |= 0b10 << 62  # variant
    value |= rand & ((1 << 62) - 1)  # rand_b (62 bits)
    return uuid.UUID(int=value)
