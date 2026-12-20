"""Leverage and liquidation maths for linear perpetual futures (knowledge base: crypto asset profile).

The liquidation buffer rule (T16): a stop loss must be hit long before the liquidation price, so the
position is closed by the user's plan, never by the exchange's liquidation engine.
"""

from __future__ import annotations

from decimal import Decimal

from .trading import Side

DEFAULT_MAINTENANCE_MARGIN = Decimal("0.005")  # 0.5%: typical first tier on Binance/Bybit USDT perps
STOP_MAX_SHARE_OF_LIQ_DISTANCE = Decimal("0.5")  # stop must sit within half the distance to liquidation


def liquidation_price(
    side: Side, entry: Decimal, leverage: Decimal, mmr: Decimal = DEFAULT_MAINTENANCE_MARGIN
) -> Decimal:
    """Approximate isolated-margin liquidation price (fees and funding ignored, so it is optimistic)."""
    if leverage <= 0:
        raise ValueError("leverage must be positive")
    if side is Side.BUY:
        return entry * (1 - 1 / leverage + mmr)
    return entry * (1 + 1 / leverage - mmr)


def liquidation_buffer_error(
    side: Side,
    entry: Decimal,
    stop: Decimal,
    leverage: Decimal,
    mmr: Decimal = DEFAULT_MAINTENANCE_MARGIN,
) -> str | None:
    """Plain message when the stop is not safely inside the liquidation price, else None."""
    liq = liquidation_price(side, entry, leverage, mmr)
    to_liq = abs(entry - liq)
    to_stop = abs(entry - stop)
    if to_stop > to_liq * STOP_MAX_SHARE_OF_LIQ_DISTANCE:
        return (
            f"At {leverage}x leverage the exchange would liquidate near {liq:.2f}. Your stop at {stop} is too "
            f"close to that. Use lower leverage or a tighter stop."
        )
    return None
