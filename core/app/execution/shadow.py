"""Shadow mode (T26): while a strategy trades in the practice account on live prices, ask the connected platform what
it would have done with the same order. Nothing is ever sent.

For every practice fill it notes the platform's own price a moment later (the delay a real order has) and whether the
broker's order check accepts the size, stop and target. The report shows how much worse real fills would have been and
how many orders would have been refused: the two things a practice account cannot show by itself.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.connectors.base import Connector
from app.connectors.errors import ConnectorError
from app.domain import Side

from .orders import ManagedOrder

log = logging.getLogger("app.shadow")
DELAY = 0.5  # seconds between the decision and a real fill (MetaTrader orders take 0.1 to 0.5 s)


class ShadowLog:
    def __init__(self, path: Path | str = ":memory:", delay: float = DELAY,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:  # fmt: skip
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("create table if not exists shadow (id text primary key, at text, strategy text, symbol text, "
                        "side text, paper_price real, real_price real, worse_by_r real, accepted integer, note text)")  # fmt: skip
        self.delay, self._sleep = delay, sleep
        self._jobs: set[asyncio.Task[None]] = set()

    def watch(self, live: Connector, order: ManagedOrder) -> None:
        job = asyncio.create_task(self.record(live, order))
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    async def record(self, live: Connector, order: ManagedOrder) -> None:
        i = order.intent
        check = getattr(live, "check", None)
        if check is None or order.fill_price is None:
            return
        await self._sleep(self.delay)
        try:
            answer = await check(i)
            q = await live.quote(i.symbol)
        except ConnectorError as e:
            log.debug("no shadow for %s: %s", i.symbol, type(e).__name__)
            return
        except Exception:
            log.exception("shadow check failed")
            return
        real = q.ask if i.side is Side.BUY else q.bid
        worse = (real - order.fill_price) * i.side.sign
        risk = abs(order.fill_price - i.stop_loss) if i.stop_loss is not None else None
        row = (order.client_order_id, datetime.now(UTC).isoformat(), order.strategy_id or "manual", i.symbol, i.side.value,
               float(order.fill_price), float(real), float(worse / risk) if risk else None, int(answer.ok),
               "" if answer.ok else str(answer.message or answer.error))  # fmt: skip
        with self.db:
            self.db.execute("insert or replace into shadow values (?,?,?,?,?,?,?,?,?,?)", row)

    def report(self) -> dict[str, Any]:
        rows = self.db.execute("select accepted, worse_by_r, note from shadow").fetchall()
        n = len(rows)
        costs = [r[1] for r in rows if r[1] is not None]
        refused = [r[2] for r in rows if not r[0]]
        average = sum(costs) / len(costs) if costs else None
        if n == 0:
            text = "No practice trade has been compared with the connected account yet."
        else:
            text = f"{n} practice trade{'s' if n != 1 else ''} compared: the broker would have refused {len(refused)}"
            if average is not None:
                how = "worse" if average >= 0 else "better"
                text += f", and real fills would have been {abs(average):.2f} R {how} on average"
            text += "."
        return {"trades": n, "refused": len(refused), "average_worse_r": average,
                "reasons": sorted(set(refused))[:5], "text": text}  # fmt: skip
