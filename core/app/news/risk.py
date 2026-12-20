"""Event risk: when NOT to open new trades (T08 part A, plus the hooks parts B/C fill in later).

``EventRiskFilter.is_blocked(symbol, t)`` combines, in order:
1. calendar no-trade windows (Tier 1: 30 min before → 30 min after; FOMC press conference: until 60 min after
   it starts; other high-impact: 15 → 15),
2. strategies flagged event-sensitive (T14): ±2 h around Tier-1 events,
3. cooldowns after shocks / breaking news (part C),
4. the spread backstop: spread > 3× its usual median blocks entries, with or without a calendar,
5. fail-closed: no fresh calendar (> 24 h) blocks FX/metal/index entries when required (Approve/Auto modes;
   in Paper and Suggest modes ideas still appear, with a warning to check for events yourself).

Blocking applies to NEW entries only. Closing a position is never blocked.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from app.data.live import SpreadTracker
from app.data.sessions import fx_week_bounds
from app.domain import AssetClass, SymbolSpec, TradingHours, canonical_symbol
from app.domain.base import DomainModel

from .calendar import Calendar
from .events import EconomicEvent, Impact, Tier, is_fomc_press_conference


class WindowSettings(DomainModel):
    tier1_before: timedelta = timedelta(minutes=30)
    tier1_after: timedelta = timedelta(minutes=30)
    fomc_press_after: timedelta = timedelta(minutes=60)
    high_before: timedelta = timedelta(minutes=15)
    high_after: timedelta = timedelta(minutes=15)
    sensitive_window: timedelta = timedelta(hours=2)
    flatten_before_tier1: timedelta | None = None  # e.g. 5 min: close/reduce intraday trades (option)
    spread_backstop_multiple: Decimal = Decimal(3)
    spread_min_samples: int = 50
    require_calendar_for_fx_metals: bool = True
    calendar_max_age: timedelta = timedelta(hours=24)
    weekend_warning_hours: float = 4.0


class BlockDecision(DomainModel):
    blocked: bool
    reason: str = ""
    until: datetime | None = None
    event: EconomicEvent | None = None


ALLOW = BlockDecision(blocked=False)


def _minutes(d: timedelta) -> int:
    return max(1, round(d.total_seconds() / 60))


def window_for(e: EconomicEvent, s: WindowSettings) -> tuple[datetime, datetime] | None:
    """The no-trade window an event creates, or None for events that do not block."""
    if e.tier is Tier.ONE:
        after = s.fomc_press_after if is_fomc_press_conference(e) else s.tier1_after
        return e.time_utc - s.tier1_before, e.time_utc + after
    if e.impact is Impact.HIGH:
        return e.time_utc - s.high_before, e.time_utc + s.high_after
    return None


@dataclass
class EventRiskFilter:
    calendar: Calendar | None
    spreads: SpreadTracker | None = None
    settings: WindowSettings = field(default_factory=WindowSettings)
    specs: Callable[[str], SymbolSpec | None] = lambda _symbol: None
    event_sensitive: set[str] = field(default_factory=set)  # strategy ids flagged by T14
    mode: Callable[[], str] | None = (
        None  # the account's autonomy level: "paper", "suggest", "approve", "auto"
    )
    _cooldowns: dict[str, tuple[datetime, str]] = field(default_factory=dict)

    # ---------------------------------------------------------------- part C hook

    def add_cooldown(self, symbol: str, until: datetime, reason: str) -> None:
        """Block new entries on ``symbol`` until ``until`` (shock detector / breaking news). A later, longer
        pause replaces a shorter one; a shorter one never cuts a longer one short."""
        key = canonical_symbol(symbol)
        cur = self._cooldowns.get(key)
        if cur is None or until >= cur[0]:
            self._cooldowns[key] = (until, reason)

    def cooldown(self, symbol: str, t: datetime) -> tuple[datetime, str] | None:
        c = self._cooldowns.get(canonical_symbol(symbol))
        return c if c is not None and t < c[0] else None

    def windows(
        self, symbol: str, start: datetime, end: datetime
    ) -> list[tuple[EconomicEvent, datetime, datetime]]:
        """Events in [start, end) that block entries on ``symbol``, with their no-trade windows (UI strip)."""
        if self.calendar is None:
            return []
        out = []
        for e in self.calendar.for_symbol(symbol, start, end):
            w = window_for(e, self.settings)
            if w is not None:
                out.append((e, w[0], w[1]))
        return out

    # ---------------------------------------------------------------- the check

    def is_blocked(
        self,
        symbol: str,
        t: datetime,
        *,
        strategy_id: str | None = None,
        spread: Decimal | None = None,
    ) -> BlockDecision:
        t = t.astimezone(UTC)
        s = self.settings
        if self.calendar is not None:
            events = self.calendar.for_symbol(symbol, t - timedelta(hours=3), t + timedelta(hours=3))
            for e in events:
                w = window_for(e, s)
                if w is not None and w[0] <= t < w[1]:
                    return BlockDecision(blocked=True, reason=_reason(e, t), until=w[1], event=e)
            if strategy_id is not None and strategy_id in self.event_sensitive:
                for e in events:
                    if e.tier is Tier.ONE and abs(e.time_utc - t) < s.sensitive_window:
                        return BlockDecision(
                            blocked=True,
                            reason=f"Paused: strategy '{strategy_id}' does badly around big news ({e.label})",
                            until=e.time_utc + s.sensitive_window,
                            event=e,
                        )
        cool = self.cooldown(symbol, t)
        if cool is not None:
            return BlockDecision(blocked=True, reason=cool[1], until=cool[0])
        if (
            spread is not None
            and self.spreads is not None
            and self.spreads.is_wide(symbol, spread, s.spread_backstop_multiple, s.spread_min_samples)
        ):
            med = self.spreads.median(symbol)
            return BlockDecision(
                blocked=True,
                reason=f"Skipped: spread {spread} is more than {s.spread_backstop_multiple}x the usual {med}",
            )
        stale = self._calendar_problem(symbol)
        if stale:
            return BlockDecision(blocked=True, reason=stale)
        return ALLOW

    def _needs_calendar(self, symbol: str) -> bool:
        spec = self.specs(symbol)
        if spec is not None:
            return spec.trading_hours is not TradingHours.ALWAYS and spec.asset_class is not AssetClass.STOCK
        return "/" not in symbol and not symbol.upper().endswith(("USDT", "USDC"))

    def _calendar_problem(self, symbol: str) -> str | None:
        s = self.settings
        if not s.require_calendar_for_fx_metals or not self._needs_calendar(symbol):
            return None
        if self.mode is not None and self.mode() in ("paper", "suggest"):
            return None  # ideas still appear, with calendar_warning()
        age = self.calendar.age() if self.calendar is not None else None
        if age is None or age > s.calendar_max_age:
            return "News calendar unavailable or out of date: new forex, metal and index trades are paused for safety"
        return None

    def calendar_warning(self) -> str | None:
        """For Suggest mode and the UI: ideas still appear, with this warning."""
        age = self.calendar.age() if self.calendar is not None else None
        if age is None or age > self.settings.calendar_max_age:
            return "News calendar unavailable — check for events yourself."
        return None

    # ---------------------------------------------------------------- other protections

    def flatten_due(self, symbol: str, t: datetime) -> EconomicEvent | None:
        """With ``flatten_before_tier1`` set: the Tier-1 event that intraday trades on ``symbol`` should be
        closed or reduced for, if it starts within that lead time."""
        lead = self.settings.flatten_before_tier1
        if lead is None or self.calendar is None:
            return None
        for e in self.calendar.for_symbol(symbol, t, t + lead, min_tier=Tier.ONE):
            if t <= e.time_utc <= t + lead:
                return e
        return None

    def weekend_warning(self, spec: SymbolSpec, t: datetime) -> str | None:
        """Positions held over the weekend can open far from Friday's close (a gap past the stop)."""
        if spec.trading_hours is TradingHours.ALWAYS:
            return None
        _, close = fx_week_bounds(t)
        left = close - t.astimezone(UTC)
        if timedelta(0) < left <= timedelta(hours=self.settings.weekend_warning_hours):
            return (
                f"The market closes for the weekend in {_minutes(left)} min. Prices can open on Monday far from "
                "Friday's close, beyond your stop. Consider closing or reducing."
            )
        return None


def _reason(e: EconomicEvent, t: datetime) -> str:
    if t < e.time_utc:
        return f"{e.label} in {_minutes(e.time_utc - t)} min"
    return f"{e.label} {_minutes(t - e.time_utc)} min ago (waiting for prices to settle)"


class _Validated(Protocol):
    strategy: str
    validated_at: datetime
    metrics: dict[str, Any]


def event_sensitive_strategies(approvals: Iterable[_Validated]) -> set[str]:
    """Strategy ids whose latest validation found results clearly worse around high-impact news (T14 → T08 B)."""
    latest: dict[str, _Validated] = {}
    for a in approvals:
        if a.strategy not in latest or a.validated_at > latest[a.strategy].validated_at:
            latest[a.strategy] = a
    return {sid for sid, a in latest.items() if (a.metrics or {}).get("event_sensitive")}
