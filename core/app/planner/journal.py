"""Plan journal: every plan, what the bot predicted, and what really happened (paper or live), side by side.
T20 builds the full journal on top of this; here it is enough to compare predictions with outcomes."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from app.domain import CloseReason, Deal, DealKind

from .planner import TradePlan

_SCHEMA = """
create table if not exists plans (
    id text primary key, created_at text, symbol text, side text, verdict text,
    p_target real, p_stop real, ev text, body text, status text default 'planned', note text default ''
);
create table if not exists plan_orders (plan_id text, position_id text, mode text, primary key (plan_id, position_id));
create table if not exists outcomes (position_id text primary key, closed_at text, pnl text, result text);
"""


class _History(Protocol):
    async def history(self, start: datetime, end: datetime) -> list[Deal]: ...


@dataclass(frozen=True)
class JournalRow:
    plan_id: str
    symbol: str
    verdict: str
    p_target: float | None
    p_stop: float | None
    status: str
    result: str | None
    pnl: Decimal | None


class PlanJournal:
    def __init__(self, path: Path | str = ":memory:") -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript(_SCHEMA)

    def record_plan(self, plan: TradePlan) -> None:
        with self.db:
            self.db.execute(
                "insert or replace into plans (id, created_at, symbol, side, verdict, p_target, p_stop, ev, body) "
                "values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (plan.id, plan.created_at.isoformat(), plan.symbol, plan.side.value if plan.side else None,
                 plan.verdict.value, plan.sim.p_target if plan.sim else None, plan.sim.p_stop if plan.sim else None,
                 str(plan.sim.ev) if plan.sim else None, plan.model_dump_json()),
            )  # fmt: skip

    def record_order(self, plan_id: str, position_id: str, mode: str) -> None:
        with self.db:
            self.db.execute(
                "insert or replace into plan_orders values (?, ?, ?)", (plan_id, position_id, mode)
            )
            self.db.execute("update plans set status=? where id=?", (mode, plan_id))

    def cancel(self, plan_id: str, note: str = "") -> None:
        with self.db:
            self.db.execute("update plans set status='cancelled', note=? where id=?", (note, plan_id))

    async def sync_outcomes(self, connector: _History, start: datetime, end: datetime) -> int:
        """Read closed positions from the platform and store their results. Returns how many were new."""
        linked = {r[0] for r in self.db.execute("select position_id from plan_orders")}
        done = {r[0] for r in self.db.execute("select position_id from outcomes")}
        pnl: dict[str, Decimal] = {}
        last: dict[str, Deal] = {}
        for d in await connector.history(start, end):
            pid = d.position_id
            if pid is not None and pid in linked and pid not in done:
                pnl[pid] = pnl.get(pid, Decimal(0)) + d.net
                if d.kind is DealKind.EXIT:
                    last[pid] = d
        new = 0
        with self.db:
            for pid, d in last.items():
                result = {CloseReason.TAKE_PROFIT: "target", CloseReason.STOP_LOSS: "stop",
                          CloseReason.STOP_OUT: "stop"}.get(d.reason or CloseReason.MANUAL, "closed early")  # fmt: skip
                self.db.execute(
                    "insert into outcomes values (?, ?, ?, ?)",
                    (pid, d.time.isoformat(), str(pnl[pid]), result),
                )
                new += 1
        return new

    def rows(self) -> list[JournalRow]:
        q = """select p.id, p.symbol, p.verdict, p.p_target, p.p_stop, p.status, o.result, o.pnl
               from plans p left join plan_orders po on po.plan_id = p.id
               left join outcomes o on o.position_id = po.position_id order by p.created_at"""
        return [
            JournalRow(r[0], r[1], r[2], r[3], r[4], r[5], r[6], Decimal(r[7]) if r[7] is not None else None)
            for r in self.db.execute(q)
        ]
