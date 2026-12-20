"""Behaviour flags from the journal (T30), the habits that cost retail traders most:

- **revenge**: a trade opened soon (≤ 60 min) after a losing trade closed, with a bigger size or risk (> 20% more);
- **stop_moved**: the stop ended further from the entry than planned (the journal tags ``stop_moved=wider``);
- **lost_more_than_planned**: worse than −1.1R (stop not honoured, or a gap);
- **overtrading**: more trades in a day than the daily limit (or, with no limit given, more than 3× the usual
  number on an active day, with at least 5 active days to compare);
- **holding_losers**: losers held on average more than 1.5× as long as winners (5+ of each);
- **closed_early**: a winner closed under 0.5R although the plan aimed for 2R or more.

Each flag names the trades and the lesson that addresses it. Patterns from fewer trades than stated are not claimed.
"""

from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any

from app.journal.analytics import green_but_bad, stop_discipline
from app.journal.trades import TradeRecord

REVENGE_WINDOW = timedelta(minutes=60)
REVENGE_SIZE_UP = Decimal("1.2")
HOLD_RATIO = 1.5
MIN_EACH = 5


@dataclass(frozen=True)
class Flag:
    kind: str
    text: str
    trades: list[str] = field(default_factory=list)
    lesson: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "text": self.text, "trades": self.trades, "lesson": self.lesson}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def revenge_trades(trades: Sequence[TradeRecord], window: timedelta = REVENGE_WINDOW) -> list[TradeRecord]:
    ts = sorted(trades, key=lambda t: t.opened_at)
    out = []
    for t in ts:
        before = [
            p for p in ts if p.net < 0 and p.closed_at <= t.opened_at and t.opened_at - p.closed_at <= window
        ]
        if not before:
            continue
        prev = max(before, key=lambda p: p.closed_at)
        bigger_lots = t.lots > prev.lots * REVENGE_SIZE_UP
        bigger_risk = (t.planned_risk is not None and prev.planned_risk is not None
                       and t.planned_risk > prev.planned_risk * REVENGE_SIZE_UP)  # fmt: skip
        if bigger_lots or bigger_risk:
            out.append(t)
    return out


def moved_stops(trades: Sequence[TradeRecord]) -> list[TradeRecord]:
    return [t for t in trades if t.tags.get("stop_moved") == "wider"]


def overtrading_days(trades: Sequence[TradeRecord], limit: int | None = None) -> dict[str, int]:
    per_day = Counter(t.opened_at.date().isoformat() for t in trades)
    if limit is not None:
        return {d: n for d, n in sorted(per_day.items()) if n > limit}
    if len(per_day) < MIN_EACH:
        return {}
    usual = statistics.median(per_day.values())
    return {d: n for d, n in sorted(per_day.items()) if n > 3 * usual and n >= 4}


def holding_losers(trades: Sequence[TradeRecord]) -> tuple[float, float] | None:
    """(average hours held for losers, for winners) when losers are held clearly longer."""
    wins = [t.hold.total_seconds() / 3600 for t in trades if t.net > 0]
    losses = [t.hold.total_seconds() / 3600 for t in trades if t.net < 0]
    if len(wins) < MIN_EACH or len(losses) < MIN_EACH:
        return None
    lw, ll = statistics.fmean(wins), statistics.fmean(losses)
    return (ll, lw) if ll > HOLD_RATIO * max(lw, 1e-9) else None


def flags(trades: Sequence[TradeRecord], *, daily_limit: int | None = None) -> list[Flag]:
    out: list[Flag] = []
    rv = revenge_trades(trades)
    if rv:
        out.append(Flag("revenge", f"{_plural(len(rv), 'trade')} opened within an hour of a loss with a bigger size: "
                                   "that is revenge trading. Keep the same small risk after a loss.",
                        [t.position_id for t in rv], "psychology"))  # fmt: skip
    mv = moved_stops(trades)
    if mv:
        out.append(Flag("stop_moved", f"The stop was moved further away on {_plural(len(mv), 'trade')}. Leave the "
                                      "stop where you planned it.", [t.position_id for t in mv], "psychology"))  # fmt: skip
    lost = [t for t in stop_discipline(trades) if t not in mv]
    if lost:
        out.append(Flag("lost_more_than_planned", f"{_plural(len(lost), 'trade')} lost more than planned (worse than "
                                                  "-1.1R): check the stop and news gaps.",
                        [t.position_id for t in lost], "stops-and-targets"))  # fmt: skip
    od = overtrading_days(trades, daily_limit)
    if od:
        days = ", ".join(f"{d} ({n})" for d, n in list(od.items())[:3])
        out.append(Flag("overtrading", f"Too many trades on {_plural(len(od), 'day')}: {days}. More trades are not "
                                       "more profit; they are more costs and more mistakes.",
                        [t.position_id for t in trades if t.opened_at.date().isoformat() in od], "psychology"))  # fmt: skip
    hl = holding_losers(trades)
    if hl:
        out.append(Flag("holding_losers", f"Losing trades were held {hl[0]:.1f} hours on average, winners only "
                                          f"{hl[1]:.1f}: let the stop close losers instead of hoping.",
                        [t.position_id for t in trades if t.net < 0], "psychology"))  # fmt: skip
    early = green_but_bad(trades)
    if early:
        out.append(Flag("closed_early", f"{_plural(len(early), 'winner')} closed under 0.5R while the plan aimed for "
                                        "2R or more.", [t.position_id for t in early], "stops-and-targets"))  # fmt: skip
    return out
