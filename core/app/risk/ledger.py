"""Risk counters that must survive restarts: daily/weekly start equity, peak, trade and loss counts, streaks,
locks, the kill switch and pending (delayed) setting changes. Stored in SQLite after every change, so
restarting the app mid-day can never reset a daily loss lock.

Trading days roll at 17:00 New York (the FX day), like broker statements.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import Field

from app.domain.base import MutableDomainModel
from app.domain.risk import RiskSettings

NY = ZoneInfo("America/New_York")
RISK_INCREASE_DELAY = timedelta(hours=24)
PRACTICE = "paper"  # account id of the app's own practice account

# fields where a HIGHER value means MORE risk allowed; for every other numeric field lower = more risk
_HIGHER_IS_LOOSER = {
    "risk_per_trade", "max_portfolio_heat", "max_cluster_heat", "correlation_threshold", "daily_loss_lock",
    "weekly_loss_lock", "max_drawdown_halt", "max_open_positions", "max_trades_per_day", "max_losses_per_day",
    "cooldown_after_losses", "max_cost_to_reward", "max_spread_to_stop", "max_stop_pct", "max_stop_pct_crypto",
    "max_stop_atr", "spread_backstop_multiple", "max_margin_share", "step_down_after_losses",
    "max_quality_multiplier",
}  # fmt: skip
_BOOL_LOOSER_WHEN = {"require_stops": False, "weekend_flatten": False}


def trading_day(t: datetime) -> date:
    return (t.astimezone(NY) + timedelta(hours=7)).date()


def _week(d: date) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def is_looser(field: str, old: Any, new: Any) -> bool:
    if field in _BOOL_LOOSER_WHEN:
        return bool(new == _BOOL_LOOSER_WHEN[field] and old != new)
    if field == "stop_discipline_r":
        return False  # only a reporting threshold
    if field in _HIGHER_IS_LOOSER:
        return bool(new > old)
    return bool(new < old)


class PendingChange(MutableDomainModel):
    value: Any
    effective_at: datetime


class LedgerState(MutableDomainModel):
    day: date | None = None
    day_start_equity: Decimal = Decimal(0)
    trades_today: int = 0
    losses_today: int = 0
    week: str = ""
    week_start_equity: Decimal = Decimal(0)
    peak_equity: Decimal = Decimal(0)
    consecutive_losses: int = 0
    last_loss_at: datetime | None = None
    halted: bool = False  # drawdown halt: paper only until the user reviews
    halt_reason: str = ""
    kill_switch: bool = False
    stop_discipline_events: int = 0  # this week
    settings: RiskSettings = Field(default_factory=RiskSettings)
    pending: dict[str, PendingChange] = Field(default_factory=dict)
    raised: bool = (
        False  # a looser limit took effect and was not confirmed since (T23; matters with real money)
    )


_SHARED = (
    "settings",
    "pending",
    "raised",
    "kill_switch",
)  # the user's limits, the same whatever platform is connected


class RiskLedger:
    """``scope`` names the platform whose counters these are (T06). Limits and the kill switch are shared by all of
    them, but equity, losses and the drawdown are counted per account: changing from a large account to a small one
    must not look like a loss. ``per_account`` does the same for the practice account and the connected account,
    which are used side by side: ``scope`` is then the practice account's."""

    def __init__(
        self, path: Path | str = ":memory:", scope: str = "state", *, per_account: bool = False
    ) -> None:
        self.scope = self.home = scope
        self.per_account = per_account
        self.lock = threading.RLock()  # plans are worked out on another thread
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("create table if not exists ledger (k text primary key, body text not null)")
        self.state = self._open(scope)

    def _open(self, scope: str) -> LedgerState:
        state = self._load(scope) or LedgerState()
        if scope != "state":
            main = self._load("state") or LedgerState()
            for name in _SHARED:
                setattr(state, name, getattr(main, name))
        return state

    @contextmanager
    def book(self, account_id: str) -> Iterator[None]:
        """Count for this account until another one is named."""
        with self.lock:
            scope = self.home if account_id == PRACTICE else f"{self.home}|{account_id}"
            if self.per_account and scope != self.scope:
                self.save()
                self.scope, self.state = scope, self._open(scope)
            yield

    def _load(self, scope: str) -> LedgerState | None:
        row = self.db.execute("select body from ledger where k = ?", (scope,)).fetchone()
        return LedgerState.model_validate_json(row[0]) if row else None

    def save(self) -> None:
        rows = [(self.scope, self.state)]
        if self.scope != "state":
            main = self._load("state") or LedgerState()
            for name in _SHARED:
                setattr(main, name, getattr(self.state, name))
            rows.append(("state", main))
        with self.db:
            self.db.executemany(
                "insert into ledger values (?, ?) on conflict(k) do update set body=excluded.body",
                [(k, s.model_dump_json()) for k, s in rows],
            )

    # ---------------------------------------------------------------- clock and equity

    def roll(self, now: datetime, equity: Decimal) -> None:
        """Start a new day/week when the trading day changes; track the equity peak; apply due settings."""
        s = self.state
        d = trading_day(now)
        changed = False
        if s.day != d:
            s.day, s.day_start_equity, s.trades_today, s.losses_today = d, equity, 0, 0
            changed = True
        if s.week != _week(d):
            s.week, s.week_start_equity, s.stop_discipline_events = _week(d), equity, 0
            changed = True
        if equity > s.peak_equity:
            s.peak_equity = equity
            changed = True
        changed |= self._apply_due(now)
        if changed:
            self.save()

    def day_pnl_pct(self, equity: Decimal) -> Decimal:
        s = self.state
        return Decimal(0) if s.day_start_equity <= 0 else equity / s.day_start_equity - 1

    def week_pnl_pct(self, equity: Decimal) -> Decimal:
        s = self.state
        return Decimal(0) if s.week_start_equity <= 0 else equity / s.week_start_equity - 1

    def drawdown_pct(self, equity: Decimal) -> Decimal:
        s = self.state
        return Decimal(0) if s.peak_equity <= 0 else 1 - equity / s.peak_equity

    # ---------------------------------------------------------------- trades

    def on_trade_opened(self, now: datetime) -> None:
        self.roll_day_only(now)
        self.state.trades_today += 1
        self.save()

    def on_trade_closed(self, net_pnl: Decimal, now: datetime, r_multiple: Decimal | None = None) -> bool:
        """Update streaks. Returns True when the loss broke stop discipline (realised R below the threshold)."""
        self.roll_day_only(now)
        s = self.state
        if net_pnl < 0:
            s.consecutive_losses += 1
            s.losses_today += 1
            s.last_loss_at = now
        elif net_pnl > 0:
            s.consecutive_losses = 0
        broke = r_multiple is not None and r_multiple < s.settings.stop_discipline_r
        if broke:
            s.stop_discipline_events += 1
        self.save()
        return broke

    def roll_day_only(self, now: datetime) -> None:
        if self.state.day != trading_day(now):
            # equity unknown here: keep the old start equity until the next roll() with a real value
            self.roll(now, self.state.day_start_equity)

    # ---------------------------------------------------------------- halts

    def halt(self, reason: str) -> None:
        self.state.halted, self.state.halt_reason = True, reason
        self.save()

    def resume_after_review(self, equity: Decimal) -> None:
        """The user reviewed the drawdown: trading may resume; the peak restarts from today's equity."""
        self.state.halted, self.state.halt_reason, self.state.peak_equity = False, "", equity
        self.save()

    def set_kill_switch(self, on: bool) -> None:
        self.state.kill_switch = on
        self.save()

    # ---------------------------------------------------------------- settings

    @property
    def settings(self) -> RiskSettings:
        return self.state.settings

    def change_settings(self, new: RiskSettings, now: datetime) -> dict[str, datetime]:
        """Stricter values apply now. Looser values (more risk) wait 24 hours. Returns {field: effective_at}
        for the delayed ones."""
        cur = self.state.settings.model_dump()
        target = new.model_dump()
        immediate = dict(cur)
        delayed: dict[str, datetime] = {}
        for k, v in target.items():
            if v == cur[k]:
                self.state.pending.pop(k, None)
                continue
            if is_looser(k, cur[k], v):
                at = now + RISK_INCREASE_DELAY
                self.state.pending[k] = PendingChange(value=v, effective_at=at)
                delayed[k] = at
            else:
                immediate[k] = v
                self.state.pending.pop(k, None)
        self.state.settings = _valid_or_keep(immediate, self.state.settings)
        self.save()
        return delayed

    def _apply_due(self, now: datetime) -> bool:
        due = {k: p for k, p in self.state.pending.items() if p.effective_at <= now}
        if not due:
            return False
        merged = self.state.settings.model_dump() | {k: p.value for k, p in due.items()}
        self.state.settings = _valid_or_keep(merged, self.state.settings)
        for k in due:
            del self.state.pending[k]
        self.state.raised = True
        return True

    def raise_unconfirmed(self, now: datetime) -> bool:
        """True from the moment a raised limit is due, even before ``roll`` has applied it."""
        return self.state.raised or any(p.effective_at <= now for p in self.state.pending.values())

    def apply_due(self, now: datetime) -> None:
        if self._apply_due(now):
            self.save()

    def confirm_raise(self) -> None:
        """The user typed the real-money confirmation, which names the limits now in force."""
        self.state.raised = False
        self.save()


def _valid_or_keep(values: dict[str, Any], old: RiskSettings) -> RiskSettings:
    try:
        return RiskSettings.model_validate(json.loads(json.dumps(values, default=str)))
    except ValueError:
        return old  # a combination that is only valid once the delayed half applies: wait for it


def utc_now() -> datetime:
    return datetime.now(UTC)
