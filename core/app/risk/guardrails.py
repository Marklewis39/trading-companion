"""Behavioural guardrails on open positions: stops may only be tightened, and weekend protection."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.domain import Position, SymbolSpec, TradingHours

FRIDAY_FLATTEN_UTC_HOUR = 20


def stop_change_error(p: Position, new_stop: Decimal | None, *, trailing: bool = False) -> str | None:
    """Stops can be tightened, never widened or removed after entry. A strategy's declared trailing logic
    (``trailing=True``) may only move the stop in the trade's favour too, so the same rule applies."""
    del trailing  # trailing stops also only tighten; kept for the call sites' clarity
    if p.stop_loss is None:
        return None  # adding a stop is always allowed
    if new_stop is None:
        return "Removing the stop loss is not allowed"
    widened = (p.stop_loss - new_stop) * p.side.sign > 0
    if widened:
        return f"Stops can only be moved closer, never further away (current {p.stop_loss}, asked {new_stop})"
    return None


def weekend_flatten_due(spec: SymbolSpec, now: datetime) -> bool:
    """Optional auto-flatten: Friday from 20:00 UTC for markets that close at the weekend."""
    if spec.trading_hours is TradingHours.ALWAYS:
        return False
    t = now.astimezone(UTC)
    return t.weekday() == 4 and t.hour >= FRIDAY_FLATTEN_UTC_HOUR


def realised_r(p_open: Decimal, p_close: Decimal, stop: Decimal | None, direction: int) -> Decimal | None:
    """Result of a closed trade in R (multiples of the planned risk). None without a stop."""
    if stop is None or stop == p_open:
        return None
    return (p_close - p_open) * direction / abs(p_open - stop)


def next_trading_day_start(now: datetime) -> datetime:
    """For messages like 'no new trades until …': the next 17:00 New York rollover, in UTC."""
    from .ledger import NY

    ny = now.astimezone(NY)
    roll = ny.replace(hour=17, minute=0, second=0, microsecond=0)
    if ny >= roll:
        roll += timedelta(days=1)
    return roll.astimezone(UTC)
