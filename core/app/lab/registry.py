"""The lab's memory (T14): every backtest tried, every holdout used, every approval given. One SQLite file.

- **Trials.** Each distinct test (strategy, parameters, markets, timeframe, data range, costs, code) is one row.
  The count and spread of their Sharpe ratios feed the Deflated Sharpe Ratio: the more you try, the higher the
  bar. Running the same test again adds to ``runs`` but is not a new trial (same data + code = same answer).
  The backtest suite and the validation lab always write here; there is no switch to turn it off.
- **Holdouts.** The last part of the history is evaluated once per (strategy, markets, timeframe). Its start date
  is locked at the first validation; a later validation with different parameters or code is flagged as
  having re-used the holdout.
- **Approvals.** Per (strategy, version, markets, timeframe, cost profile): status, the numbers it passed with,
  and when it must be re-validated.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from app.config import default_data_dir

REVALIDATE_AFTER = timedelta(days=182)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trials (
  fingerprint TEXT PRIMARY KEY, family TEXT NOT NULL, strategy TEXT NOT NULL, params TEXT NOT NULL,
  symbols TEXT NOT NULL, timeframe TEXT NOT NULL, start TEXT, end TEXT, sharpe REAL, sharpe_annual REAL,
  trades INTEGER, source TEXT NOT NULL, first_run TEXT NOT NULL, last_run TEXT NOT NULL, runs INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS trials_family ON trials(family);
CREATE TABLE IF NOT EXISTS holdouts (
  key TEXT PRIMARY KEY, start TEXT NOT NULL, params TEXT NOT NULL, code TEXT NOT NULL, result TEXT NOT NULL,
  used_at TEXT NOT NULL, reuses INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS approvals (
  key TEXT PRIMARY KEY, strategy TEXT NOT NULL, version TEXT NOT NULL, symbols TEXT NOT NULL,
  timeframe TEXT NOT NULL, cost_profile TEXT NOT NULL, status TEXT NOT NULL, params TEXT NOT NULL,
  metrics TEXT NOT NULL, validated_at TEXT NOT NULL, expires TEXT NOT NULL, reason TEXT NOT NULL,
  report TEXT NOT NULL DEFAULT '');
"""


def family(strategy_id: str, timeframe: str) -> str:
    """Trials are counted per strategy and timeframe: trying it on other markets is a trial too."""
    return f"{strategy_id}|{timeframe}"


class ApprovalStatus(StrEnum):
    EXPERIMENTAL = "experimental"  # failed or not yet validated: paper only
    PAPER = "paper"  # passed the history checks; collecting paper-trading evidence
    APPROVED = "approved"  # passed everything: may trade live within the user's autonomy settings
    RETIRED = "retired"


@dataclass
class Approval:
    strategy: str
    version: str
    symbols: list[str]
    timeframe: str
    cost_profile: str
    status: ApprovalStatus
    params: dict[str, Any]
    metrics: dict[str, Any]
    validated_at: datetime
    expires: datetime
    reason: str = ""
    report: str = ""
    key: str = field(default="")

    def __post_init__(self) -> None:
        if not self.key:
            self.key = approval_key(
                self.strategy, self.version, self.symbols, self.timeframe, self.cost_profile
            )

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "strategy": self.strategy, "version": self.version, "symbols": self.symbols,
                "timeframe": self.timeframe, "cost_profile": self.cost_profile, "status": self.status.value,
                "params": self.params, "metrics": self.metrics, "validated_at": self.validated_at.isoformat(),
                "expires": self.expires.isoformat(), "reason": self.reason, "report": self.report}  # fmt: skip


def approval_key(
    strategy: str, version: str, symbols: Sequence[str], timeframe: str, cost_profile: str
) -> str:
    return "|".join([strategy, version, ",".join(sorted(symbols)), timeframe, cost_profile])


class LabRegistry:
    def __init__(self, path: Path | str = ":memory:") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.executescript(_SCHEMA)
        self._db.commit()

    @classmethod
    def default(cls) -> LabRegistry:
        """The registry in the app's data folder (``~/.trading-companion/lab.db``)."""
        return cls(default_data_dir() / "lab.db")

    def close(self) -> None:
        self._db.close()

    # ------------------------------------------------------------------ trials

    def log_trial(self, *, fingerprint: str, strategy: str, params: dict[str, Any], symbols: Sequence[str],
                  timeframe: str, start: datetime | None, end: datetime | None, sharpe: float | None,
                  sharpe_annual: float | None, trades: int, source: str) -> None:  # fmt: skip
        now = datetime.now(UTC).isoformat()
        self._db.execute(
            """INSERT INTO trials VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)
               ON CONFLICT(fingerprint) DO UPDATE SET runs = runs + 1, last_run = excluded.last_run""",
            (fingerprint, family(strategy, timeframe), strategy, json.dumps(params, sort_keys=True, default=str),
             ",".join(sorted(symbols)), timeframe, start.isoformat() if start else None,
             end.isoformat() if end else None, sharpe, sharpe_annual, trades, source, now, now),
        )  # fmt: skip
        self._db.commit()

    def trials(self, strategy: str, timeframe: str) -> list[dict[str, Any]]:
        cur = self._db.execute(
            "SELECT fingerprint, params, symbols, start, end, sharpe, sharpe_annual, trades, source, runs "
            "FROM trials WHERE family = ? ORDER BY first_run",
            (family(strategy, timeframe),),
        )
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]

    def trial_count(self, strategy: str, timeframe: str) -> int:
        row = self._db.execute("SELECT COUNT(*) FROM trials WHERE family = ?", (family(strategy, timeframe),))
        return int(row.fetchone()[0])

    def trial_sharpes(self, strategy: str, timeframe: str) -> list[float]:
        cur = self._db.execute(
            "SELECT sharpe FROM trials WHERE family = ? AND sharpe IS NOT NULL",
            (family(strategy, timeframe),),
        )
        return [float(r[0]) for r in cur.fetchall()]

    # ---------------------------------------------------------------- holdouts

    def holdout(self, key: str) -> dict[str, Any] | None:
        row = self._db.execute(
            "SELECT start, params, code, result, used_at, reuses FROM holdouts WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        return {"start": datetime.fromisoformat(row[0]), "params": json.loads(row[1]), "code": row[2],
                "result": json.loads(row[3]), "used_at": datetime.fromisoformat(row[4]), "reuses": row[5]}  # fmt: skip

    def lock_holdout(self, key: str, start: datetime, params: dict[str, Any], code: str,
                     result: dict[str, Any]) -> None:  # fmt: skip
        """Record the one evaluation of this holdout. A second call only counts a re-use: the first result stays."""
        self._db.execute(
            """INSERT INTO holdouts VALUES (?,?,?,?,?,?,0)
               ON CONFLICT(key) DO UPDATE SET reuses = reuses + 1""",
            (key, start.isoformat(), json.dumps(params, sort_keys=True, default=str), code,
             json.dumps(result, default=str), datetime.now(UTC).isoformat()),
        )  # fmt: skip
        self._db.commit()

    # --------------------------------------------------------------- approvals

    def save_approval(self, a: Approval) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO approvals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (a.key, a.strategy, a.version, ",".join(sorted(a.symbols)), a.timeframe, a.cost_profile,
             a.status.value, json.dumps(a.params, default=str), json.dumps(a.metrics, default=str),
             a.validated_at.isoformat(), a.expires.isoformat(), a.reason, a.report),
        )  # fmt: skip
        self._db.commit()

    def approvals(self, strategy: str | None = None) -> list[Approval]:
        q = (
            "SELECT * FROM approvals"
            + (" WHERE strategy = ?" if strategy else "")
            + " ORDER BY validated_at DESC"
        )
        rows = self._db.execute(q, (strategy,) if strategy else ()).fetchall()
        return [Approval(key=r[0], strategy=r[1], version=r[2], symbols=r[3].split(",") if r[3] else [],
                         timeframe=r[4], cost_profile=r[5], status=ApprovalStatus(r[6]), params=json.loads(r[7]),
                         metrics=json.loads(r[8]), validated_at=datetime.fromisoformat(r[9]),
                         expires=datetime.fromisoformat(r[10]), reason=r[11], report=r[12]) for r in rows]  # fmt: skip

    def approval(self, key: str) -> Approval | None:
        return next((a for a in self.approvals() if a.key == key), None)

    def set_status(self, key: str, status: ApprovalStatus, reason: str) -> Approval | None:
        a = self.approval(key)
        if a is None:
            return None
        a.status, a.reason = status, reason
        self.save_approval(a)
        return a
