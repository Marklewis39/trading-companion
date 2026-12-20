"""Connection test on a DEMO account (T26): the short version of the connector test suite, run from the app.

It places the smallest possible orders: a trade with stop and target, a duplicate of it, a tighter stop, a close, and
a waiting order far from the price that is cancelled again. It refuses to start on anything but a demo account, and it
always tries to clean up what it opened.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any

from app.connectors.base import Connector
from app.connectors.errors import ConnectorError
from app.domain import OrderIntent, OrderType, Side, price_round


class BrokerTestError(Exception):
    """What did not work, in plain words."""


def _need(ok: object, text: str) -> None:
    if not ok:
        raise BrokerTestError(text)


async def run(
    conn: Connector, symbol: str, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
) -> list[str]:
    """Returns the steps that passed; raises ``BrokerTestError`` with the first one that did not."""
    if not getattr(conn, "is_demo", False):
        raise BrokerTestError("This test places small orders, so it only runs on a demo account.")
    steps: list[str] = []
    position: str | None = None
    waiting: str | None = None
    try:
        spec = next((s for s in await conn.list_symbols() if s.symbol == symbol), None)
        _need(spec, f"{symbol} is not available on this account.")
        assert spec is not None
        q = await conn.quote(symbol)
        dist = max(
            price_round(q.ask * Decimal("0.005"), spec.tick_size), spec.point * spec.stops_level_points * 2
        )
        stop, target = (
            price_round(q.bid - dist, spec.tick_size),
            price_round(q.bid + dist * 2, spec.tick_size),
        )
        steps.append(f"{symbol} has a live price")

        intent = OrderIntent(
            symbol=symbol, side=Side.BUY, lots=spec.lot_min, stop_loss=stop, take_profit=target
        )
        started = q.ts
        ack = await conn.place(intent)
        _need(ack.ok and ack.position_id, f"The smallest trade was refused: {ack.message or ack.error}")
        position = ack.position_id
        steps.append(f"a trade of {spec.lot_min} lots was filled")

        async def mine() -> list[Any]:
            return [p for p in await conn.positions() if p.id == position]

        found = await mine()
        _need(found and found[0].stop_loss is not None, "The trade has no stop-loss at the broker.")
        steps.append("the stop-loss is held by the broker")

        again = await conn.place(intent)
        same = [
            p
            for p in await conn.positions()
            if p.symbol == symbol and p.client_order_id == intent.client_order_id
        ]
        _need(again.duplicate and len(same) == 1, "Sending the same order twice opened a second trade.")
        steps.append("the same order sent twice opened one trade only")

        tighter = price_round(stop + dist / 4, spec.tick_size)
        ack = await conn.modify(str(position), stop_loss=tighter, take_profit=target)
        _need(ack.ok, f"The stop could not be moved: {ack.message or ack.error}")
        _need((await mine())[0].stop_loss == tighter, "The broker did not keep the new stop.")
        steps.append("the stop was moved closer")

        ack = await conn.close(str(position))
        _need(ack.ok, f"The trade could not be closed: {ack.message or ack.error}")
        _need(not await mine(), "The trade is still open after closing it.")
        steps.append("the trade was closed")

        for _ in range(5):  # brokers book the closing deal a moment later
            deals = await conn.history(started - timedelta(minutes=5), started + timedelta(hours=1))
            if sum(1 for d in deals if d.position_id == position) >= 2:
                break
            await sleep(0.5)
        else:
            raise BrokerTestError("The closed trade does not show up in the account history.")
        position = None
        steps.append("the account history shows the trade")

        q = await conn.quote(symbol)
        price = price_round(q.bid - dist * 4, spec.tick_size)
        ack = await conn.place(OrderIntent(symbol=symbol, side=Side.BUY, type=OrderType.LIMIT, price=price, lots=spec.lot_min,
                                           stop_loss=price_round(price - dist, spec.tick_size)))  # fmt: skip
        _need(ack.ok and ack.order_id, f"A waiting order was refused: {ack.message or ack.error}")
        waiting = ack.order_id
        _need((await conn.cancel(str(waiting))).ok, "The waiting order could not be cancelled.")
        _need(
            waiting not in {o.id for o in await conn.orders()},
            "The waiting order is still there after cancelling.",
        )
        waiting = None
        steps.append("a waiting order was placed and cancelled")
        return steps
    except ConnectorError as e:
        raise BrokerTestError(f"{e}" or "The platform did not answer.") from e
    finally:
        with contextlib.suppress(ConnectorError):
            if position is not None:
                await conn.close(position)
            if waiting is not None:
                await conn.cancel(waiting)
