"""Pre-send audit: the last checks before an order leaves the app (T17). Every failure is reported."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from app.domain import AccountState, OrderType, Position, Quote, Side, SymbolSpec
from app.domain.risk import RiskSettings
from app.domain.sizing import lots_valid
from app.domain.validation import pending_price_error, stops_error
from app.risk.correlation import Correlations, correlated_group

from .orders import ManagedOrder

MAX_TICK_AGE = timedelta(seconds=10)
MAX_RUNAWAY_OF_STOP = Decimal("0.5")


def _finite(*xs: Decimal | None) -> bool:
    return all(x is not None and x.is_finite() and x > 0 for x in xs)


def pre_send_audit(
    order: ManagedOrder,
    spec: SymbolSpec,
    quote: Quote,
    account: AccountState,
    positions: Sequence[Position],
    now: datetime,
    *,
    settings: RiskSettings,
    correlations: Correlations,
    positions_at_approval: set[str],
    kill_switch: bool,
    connected: bool,
    spread_median: Decimal | None = None,
) -> list[str]:
    i = order.intent
    problems: list[str] = []
    # 1. fresh data
    if now - quote.ts > MAX_TICK_AGE:
        problems.append(f"Price is {int((now - quote.ts).total_seconds())} s old: no fresh quote")
    if (
        order.signal_bar_close
        and order.timeframe
        and now - order.signal_bar_close > 2 * order.timeframe.delta + MAX_TICK_AGE
    ):
        problems.append("The signal is from an old bar: re-check before trading")
    # 4. sane numbers (first: later checks need them)
    if not _finite(i.lots, i.stop_loss, quote.bid, quote.ask) or (
        i.take_profit is not None and not _finite(i.take_profit)
    ):
        problems.append("Size, stop or price is missing or not a valid number")
        return problems
    assert i.stop_loss is not None
    if not lots_valid(spec, i.lots):
        problems.append(f"{i.lots} lots is not a valid size for {spec.symbol}")
    if order.approved_lots is not None and i.lots > order.approved_lots:
        problems.append("Size is larger than the risk manager approved")
    fill = quote.ask if i.side is Side.BUY else quote.bid
    ref = i.price if i.type is not OrderType.MARKET and i.price is not None else fill
    # 2. price has not run away
    stop_dist = abs(ref - i.stop_loss)
    if order.planned_entry is not None and abs(fill - order.planned_entry) > MAX_RUNAWAY_OF_STOP * stop_dist:
        problems.append(f"Price moved too far from the planned entry ({order.planned_entry} → {fill})")
    if i.type is not OrderType.MARKET and i.price is not None:
        err = pending_price_error(i.side, i.type, i.price, quote)
        if err:
            problems.append(err[0].upper() + err[1:])
    # 3. geometry against the FILL price
    err = stops_error(spec, i.side, ref, i.stop_loss, i.take_profit)
    if err:
        problems.append(err[0].upper() + err[1:])
    # 5. state unchanged
    if kill_switch:
        problems.append("The kill switch is on")
    if not connected:
        problems.append("Not connected to the platform")
    if not account.trade_allowed:
        problems.append("Trading is disabled on this account")
    new_ids = {p.id for p in positions} - positions_at_approval
    new_syms = [p.symbol for p in positions if p.id in new_ids]
    if new_syms and correlated_group(spec.symbol, new_syms, correlations, settings.correlation_threshold):
        problems.append("A related position was opened since this was approved: re-check the risk")
    # 6. live spread vs limits
    spread = quote.spread
    if stop_dist > 0 and spread > settings.max_spread_to_stop * stop_dist:
        problems.append("Spread widened since approval: too wide for this stop now")
    if spread_median and spread > settings.spread_backstop_multiple * spread_median:
        problems.append("Spread is unusually wide right now")
    if not math.isfinite(float(spread)):
        problems.append("Spread is not a valid number")
    return problems
