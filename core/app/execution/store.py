"""What the engine must still know after a restart (T26): its own orders, and the positions it was watching.

Without this, a trade that the broker closed while the app was off would be missing from the journal and from the
day's loss count, and ``STOP_ALL`` would not recognise the app's own trades. Kept per account, so connecting another
account never mixes them up.
"""

from __future__ import annotations

import json
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.domain import Position

from .orders import TERMINAL, ManagedOrder


class OrderStore:
    def __init__(self, path: Path | str = ":memory:") -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("create table if not exists engine_orders (id text primary key, account text not null, "
                        "open integer not null, body text not null)")  # fmt: skip
        self.db.execute("create table if not exists engine_positions (account text not null, id text not null, "
                        "body text not null, primary key (account, id))")  # fmt: skip
        self._orders: dict[str, str] = {}
        self._positions: dict[str, dict[str, str]] = {}

    def load_orders(self, account: str) -> list[tuple[ManagedOrder, Decimal | None, Decimal | None]]:
        """Open orders of this account: (order, planned money at risk, the same as a share of equity)."""
        with self.db:
            self.db.execute("delete from engine_orders where account = ? and open = 0", (account,))
        out = []
        for (body,) in self.db.execute("select body from engine_orders where account = ?", (account,)):
            d: dict[str, Any] = json.loads(body)
            out.append(
                (ManagedOrder.model_validate(d["order"]), _dec(d.get("risk")), _dec(d.get("risk_pct")))
            )
        return out

    def save_order(self, account: str, o: ManagedOrder, risk: Decimal | None, pct: Decimal | None) -> None:
        body = json.dumps({"order": o.model_dump(mode="json"), "risk": _str(risk), "risk_pct": _str(pct)})
        if self._orders.get(o.client_order_id) == body:
            return
        with self.db:
            self.db.execute("insert or replace into engine_orders values (?, ?, ?, ?)",
                            (o.client_order_id, account, int(o.state not in TERMINAL), body))  # fmt: skip
        self._orders[o.client_order_id] = body

    def load_positions(self, account: str) -> dict[str, Position]:
        rows = self.db.execute("select id, body from engine_positions where account = ?", (account,))
        return {i: Position.model_validate_json(b) for i, b in rows}

    def save_positions(self, account: str, positions: dict[str, Position]) -> None:
        new = {i: p.model_dump_json() for i, p in positions.items()}
        if self._positions.get(account) == new:
            return
        with self.db:
            self.db.execute("delete from engine_positions where account = ?", (account,))
            self.db.executemany("insert into engine_positions values (?, ?, ?)", [(account, i, b) for i, b in new.items()])  # fmt: skip
        self._positions[account] = new


def _dec(v: str | None) -> Decimal | None:
    return None if v is None else Decimal(v)


def _str(v: Decimal | None) -> str | None:
    return None if v is None else str(v)
