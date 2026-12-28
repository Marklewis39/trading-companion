"""Autonomy per account and per strategy, and the rules for unlocking Auto mode (T17, ARCHITECTURE §6).

Effective mode = the strategy's own setting, but never above the account's. Auto is unlocked only after 30
days of paper trading with results inside the simulated band, or when the user types the exact phrase
"I understand the risks". Lowering a mode always works at once.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import Field

from app.domain import AutonomyLevel
from app.domain.base import MutableDomainModel

OVERRIDE_PHRASE = "I understand the risks"
PAPER_DAYS_FOR_AUTO = 30


class AutoLockedError(Exception):
    pass


class PermissionState(MutableDomainModel):
    account: AutonomyLevel = AutonomyLevel.PAPER
    strategies: dict[str, AutonomyLevel] = Field(default_factory=dict)
    paper_started: datetime | None = None
    paper_inside_band: bool = False  # set by the T14 live monitor
    auto_override_at: datetime | None = None
    auto_paused: str = ""  # reason auto mode was paused (reconciliation mismatch, STOP file...)


class PermissionStore:
    def __init__(self, account_id: str, path: Path | str = ":memory:") -> None:
        self.account_id = account_id
        # T26: what is still open on the go-live checklist (items 1-6), and whether real money is connected.
        # With real money the typed phrase is not enough: Auto waits for the whole list.
        self.missing: Callable[[], list[str]] | None = None
        self.real_money: Callable[[], bool] = lambda: False
        # T23: a raised risk limit took effect. Real money waits in Paper until the user confirms again.
        self.confirm_again: Callable[[], bool] = lambda: False
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute(
            "create table if not exists permissions (account text primary key, body text not null)"
        )
        row = self.db.execute("select body from permissions where account=?", (account_id,)).fetchone()
        self.state = PermissionState.model_validate_json(row[0]) if row else PermissionState()

    def _save(self) -> None:
        with self.db:
            self.db.execute(
                "insert into permissions values (?, ?) on conflict(account) do update set body=excluded.body",
                (self.account_id, self.state.model_dump_json()),
            )

    # ---------------------------------------------------------------- auto unlock

    def auto_unlocked(self, now: datetime) -> bool:
        s = self.state
        real = self.real_money()
        if s.auto_override_at is not None and not real:
            return True
        if self.missing is not None and (real or s.paper_started is not None):
            return not self.missing()
        return (
            s.paper_started is not None
            and now - s.paper_started >= timedelta(days=PAPER_DAYS_FOR_AUTO)
            and s.paper_inside_band
        )

    def auto_lock_reason(self, now: datetime) -> str:
        s = self.state
        if s.paper_started is None:
            return f"Auto mode unlocks after {PAPER_DAYS_FOR_AUTO} days of paper trading. Paper trading has not started yet"
        if self.missing is not None and self.missing():
            return "Still open on the go-live checklist: " + "; ".join(self.missing())
        days = (now - s.paper_started).days
        if days < PAPER_DAYS_FOR_AUTO:
            return f"Auto mode unlocks after {PAPER_DAYS_FOR_AUTO} days of paper trading ({days} so far)"
        if not s.paper_inside_band:
            return "Paper results were outside the range the simulations expected, so Auto mode stays locked"
        return ""

    def start_paper(self, now: datetime) -> None:
        if self.state.paper_started is None:
            self.state.paper_started = now
            self._save()

    def set_paper_inside_band(self, ok: bool) -> None:
        self.state.paper_inside_band = ok
        self._save()

    # ---------------------------------------------------------------- modes

    def set_account_mode(self, level: AutonomyLevel, now: datetime, typed_phrase: str | None = None) -> None:
        if level is AutonomyLevel.AUTO and not self.auto_unlocked(now):
            if self.real_money():
                raise AutoLockedError(
                    self.auto_lock_reason(now) + ". With real money there is no way around it"
                )
            if typed_phrase is None or typed_phrase.strip() != OVERRIDE_PHRASE:
                raise AutoLockedError(
                    self.auto_lock_reason(now) + f'. To override, type exactly: "{OVERRIDE_PHRASE}"'
                )
            self.state.auto_override_at = now
        if level is AutonomyLevel.AUTO:
            self.state.auto_paused = ""  # chosen again by the user, after the warning
        if level is AutonomyLevel.PAPER:
            self.start_paper(now)
        self.state.account = level
        self._save()

    def set_strategy_mode(self, strategy_id: str, level: AutonomyLevel) -> None:
        self.state.strategies[strategy_id] = level
        self._save()

    def effective(self, strategy_id: str | None) -> AutonomyLevel:
        if self.real_money() and self.confirm_again():
            return AutonomyLevel.PAPER
        acct = self.state.account
        if acct is AutonomyLevel.AUTO and self.state.auto_paused:
            acct = AutonomyLevel.APPROVE
        if acct is AutonomyLevel.AUTO and self.real_money() and (self.missing is None or self.missing()):
            acct = AutonomyLevel.APPROVE  # Auto was unlocked for a demo account, not for this one
        if strategy_id is None or strategy_id not in self.state.strategies:
            return acct
        strat = self.state.strategies[strategy_id]
        return strat if strat.rank <= acct.rank else acct

    def pause_auto(self, reason: str) -> None:
        self.state.auto_paused = reason
        self._save()

    def resume_auto(self) -> None:
        self.state.auto_paused = ""
        self._save()
