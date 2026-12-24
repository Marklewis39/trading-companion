"""Trade journal (T20): every closed trade with plan vs reality, R, MAE/MFE, costs and tags — and every idea
that was NOT taken, with all its reasons, next to them."""

from __future__ import annotations

import csv
import json
import sqlite3
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import Field

from app.domain import Deal, DealKind, Position, Side
from app.domain.base import DomainModel


class TradeRecord(DomainModel):
    position_id: str
    symbol: str
    side: Side
    strategy: str = "manual"
    opened_at: datetime
    closed_at: datetime
    lots: Decimal
    planned_entry: Decimal | None = None
    entry: Decimal
    planned_stop: Decimal | None = None
    planned_target: Decimal | None = None
    exit: Decimal
    planned_risk: Decimal | None = None  # account currency
    planned_r: Decimal | None = None  # target distance ÷ stop distance
    gross: Decimal
    commission: Decimal = Decimal(0)
    swap: Decimal = Decimal(0)
    net: Decimal
    mae: Decimal | None = None  # worst price excursion against the trade (price units)
    mfe: Decimal | None = None  # best excursion in favour
    session: str = ""
    regime: str = ""
    rationale: list[str] = Field(default_factory=list)
    tags: dict[str, str] = Field(
        default_factory=dict
    )  # market condition, trigger type, zone type, rule breaks…
    note: str = ""
    emotion: str = ""
    predicted_p_target: float | None = None
    predicted_p_win: float | None = None  # T27: the model's stated chance of a net win at entry

    @property
    def realised_r(self) -> Decimal | None:
        return self.net / self.planned_risk if self.planned_risk else None

    @property
    def hold(self) -> timedelta:
        return self.closed_at - self.opened_at

    @property
    def weekday(self) -> str:
        return self.opened_at.strftime("%A")


def _cell(value: Any) -> Any:
    """Text that starts like a formula is quoted, so a trade comment can never run as one in Excel."""
    if value is None:
        return ""
    return f"'{value}" if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


class SignalRecord(DomainModel):
    """A trade idea, taken or skipped. Skipped ideas keep every reason (risk, news, pre-send audit)."""

    id: str
    at: datetime
    symbol: str
    side: Side
    strategy: str = "manual"
    taken: bool
    reasons: list[str] = Field(default_factory=list)
    entry: Decimal | None = None
    stop: Decimal | None = None
    target: Decimal | None = None
    outcome_if_taken: str | None = None  # "target" / "stop" / "neither": filled later by replaying the idea


def trade_from_deals(
    position: Position,
    deals: Sequence[Deal],
    *,
    strategy: str = "manual",
    planned_entry: Decimal | None = None,
    planned_stop: Decimal | None = None,
    planned_target: Decimal | None = None,
    planned_risk: Decimal | None = None,
    highs: Sequence[Decimal] = (),
    lows: Sequence[Decimal] = (),
    **extra: Any,
) -> TradeRecord:
    """Build the journal row from the platform's deals (the source of truth) and the plan."""
    mine = [d for d in deals if d.position_id == position.id]
    exits = [d for d in mine if d.kind is DealKind.EXIT]
    if not exits:
        raise ValueError(f"position {position.id} has no closing deal yet")
    lots_out = sum((d.lots for d in exits), Decimal(0))
    exit_px = sum(((d.price or Decimal(0)) * d.lots for d in exits), Decimal(0)) / lots_out
    gross = sum((d.profit for d in mine), Decimal(0))
    commission = sum((d.commission for d in mine), Decimal(0))
    swap = sum((d.swap for d in mine), Decimal(0))
    sign = position.side.sign
    mae = mfe = None
    if highs and lows:
        if position.side is Side.BUY:
            mae, mfe = (
                max(position.open_price - min(lows), Decimal(0)),
                max(max(highs) - position.open_price, Decimal(0)),
            )
        else:
            mae, mfe = (
                max(max(highs) - position.open_price, Decimal(0)),
                max(position.open_price - min(lows), Decimal(0)),
            )
    planned_r = None
    if planned_stop is not None and planned_target is not None:
        ref = planned_entry or position.open_price
        if ref != planned_stop:
            planned_r = abs(planned_target - ref) / abs(ref - planned_stop)
    del sign
    return TradeRecord(
        position_id=position.id, symbol=position.symbol, side=position.side, strategy=strategy,
        opened_at=position.open_time, closed_at=max(d.time for d in exits), lots=position.lots,
        planned_entry=planned_entry, entry=position.open_price, planned_stop=planned_stop, planned_target=planned_target,
        exit=exit_px, planned_risk=planned_risk, planned_r=planned_r, gross=gross, commission=commission, swap=swap,
        net=gross + commission + swap, mae=mae, mfe=mfe, **extra,
    )  # fmt: skip


class TradeJournal:
    def __init__(self, path: Path | str = ":memory:") -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript(
            "create table if not exists journal_entries (position_id text primary key, closed_at text, body text);"
            "create table if not exists signals (id text primary key, at text, taken integer, body text);"
            "create table if not exists debriefs (position_id text primary key, closed_at text, body text);"
            "create table if not exists notes (position_id text primary key, at text, body text);"
        )

    def set_note(self, position_id: str, text: str, at: datetime) -> None:
        """T22: the user's own note on a closed trade (empty text removes it)."""
        with self.db:
            if text.strip():
                self.db.execute("insert or replace into notes values (?, ?, ?)",
                                (position_id, at.isoformat(), text.strip()))  # fmt: skip
            else:
                self.db.execute("delete from notes where position_id = ?", (position_id,))

    def notes(self) -> dict[str, str]:
        return dict(self.db.execute("select position_id, body from notes").fetchall())

    def record_debrief(self, position_id: str, closed_at: datetime, body: dict[str, Any]) -> None:
        """T30: the debrief card for a closed trade (made by ``app.coach``), kept next to the trade."""
        with self.db:
            self.db.execute("insert or replace into debriefs values (?, ?, ?)",
                            (position_id, closed_at.isoformat(), json.dumps(body, default=str)))  # fmt: skip

    def debriefs(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.execute("select body from debriefs order by closed_at desc limit ?", (limit,))
        return [json.loads(b) for (b,) in rows]

    def debrief(self, position_id: str) -> dict[str, Any] | None:
        row = self.db.execute("select body from debriefs where position_id = ?", (position_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def record_trade(self, t: TradeRecord) -> None:
        with self.db:
            self.db.execute(
                "insert or replace into journal_entries values (?, ?, ?)",
                (t.position_id, t.closed_at.isoformat(), t.model_dump_json()),
            )

    def annotate(
        self,
        position_id: str,
        *,
        note: str | None = None,
        emotion: str | None = None,
        tags: dict[str, str] | None = None,
    ) -> TradeRecord:
        row = self.db.execute(
            "select body from journal_entries where position_id=?", (position_id,)
        ).fetchone()
        t = TradeRecord.model_validate_json(row[0])
        upd: dict[str, Any] = {}
        if note is not None:
            upd["note"] = note
        if emotion is not None:
            upd["emotion"] = emotion
        if tags:
            upd["tags"] = t.tags | tags
        t = t.model_copy(update=upd)
        self.record_trade(t)
        return t

    def record_signal(self, s: SignalRecord) -> None:
        with self.db:
            self.db.execute(
                "insert or replace into signals values (?, ?, ?, ?)",
                (s.id, s.at.isoformat(), int(s.taken), s.model_dump_json()),
            )

    def trades(self, start: datetime | None = None, end: datetime | None = None) -> list[TradeRecord]:
        q = "select body from journal_entries where 1=1"
        args: list[str] = []
        if start:
            q, args = q + " and closed_at >= ?", [*args, start.isoformat()]
        if end:
            q, args = q + " and closed_at < ?", [*args, end.isoformat()]
        return [
            TradeRecord.model_validate_json(b) for (b,) in self.db.execute(q + " order by closed_at", args)
        ]

    def signals(
        self, start: datetime | None = None, end: datetime | None = None, *, taken: bool | None = None
    ) -> list[SignalRecord]:
        q = "select body from signals where 1=1"
        args: list[str] = []
        if start:
            q, args = q + " and at >= ?", [*args, start.isoformat()]
        if end:
            q, args = q + " and at < ?", [*args, end.isoformat()]
        if taken is not None:
            q, args = q + " and taken = ?", [*args, str(int(taken))]
        return [SignalRecord.model_validate_json(b) for (b,) in self.db.execute(q + " order by at", args)]

    def export_csv(self, path: Path) -> int:
        """All closed trades as a spreadsheet file. Returns the number of trades."""
        rows, notes = self.trades(), self.notes()
        cols = ["position_id", "symbol", "side", "strategy", "opened_at", "closed_at", "lots", "entry", "exit",
                "planned_stop", "planned_target", "planned_risk", "planned_r", "realised_r", "gross", "commission",
                "swap", "net", "mae", "mfe", "session", "regime", "note", "emotion"]  # fmt: skip
        with path.open("w", newline="", encoding="utf-8-sig") as f:  # the mark makes Excel read it as UTF-8
            w = csv.writer(f)
            w.writerow(cols)
            for t in rows:
                d = t.model_dump()
                d["realised_r"] = t.realised_r
                d["note"] = notes.get(t.position_id) or t.note
                w.writerow([_cell(d.get(c)) for c in cols])
        return len(rows)
