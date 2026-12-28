"""Kill switch: one button → cancel every pending order, optionally close every position, block new trades
(and the execution engine turns auto mode off). Works through any connector; everything runs at once."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from app.connectors.base import Connector
from app.connectors.errors import ConnectorError
from app.domain import OrderStatus

from .ledger import RiskLedger


@dataclass
class KillReport:
    cancelled: list[str] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    to_do: list[str] = field(default_factory=list)  # manual mode: the user must close these themselves
    failed: dict[str, str] = field(default_factory=dict)
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.failed


async def kill_switch(connector: Connector, ledger: RiskLedger, *, close_positions: bool = True,
                      timeout: float = 10.0) -> KillReport:  # fmt: skip
    t0 = time.perf_counter()
    ledger.set_kill_switch(True)  # first: nothing new may be opened while we clean up
    report = KillReport()

    async def cancel(order_id: str) -> None:
        try:
            ack = await connector.cancel(order_id)
            if ack.ok:
                report.cancelled.append(order_id)
            else:
                report.failed[order_id] = ack.message or str(ack.error)
        except Exception as e:  # report and carry on with the rest
            report.failed[order_id] = str(e)

    async def close(position_id: str) -> None:
        try:
            ack = await connector.close(position_id)
            if ack.ok and ack.status is OrderStatus.WORKING:
                report.to_do.append(position_id)
            elif ack.ok:
                report.closed.append(position_id)
            else:
                report.failed[position_id] = ack.message or str(ack.error)
        except Exception as e:
            report.failed[position_id] = str(e)

    jobs = []
    try:
        jobs += [cancel(o.id) for o in await connector.orders()]
    except ConnectorError as e:  # still close the trades
        report.failed["orders"] = str(e)
    if close_positions:
        try:
            jobs += [close(p.id) for p in await connector.positions()]
        except ConnectorError as e:
            report.failed["positions"] = str(e)
    try:
        await asyncio.wait_for(asyncio.gather(*jobs), timeout)
    except TimeoutError:
        report.failed["timeout"] = f"not finished after {timeout:.0f} s: check the platform"
    report.seconds = time.perf_counter() - t0
    return report
