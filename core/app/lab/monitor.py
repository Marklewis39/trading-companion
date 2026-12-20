"""Live monitoring of approved strategies (T14).

An approval is a promise that live results will look like the backtest's. The monitor checks that promise:

- live drawdown (in R) deeper than 95% of simulated runs with the same number of trades, or twice the
  drawdown the walk-forward test showed;
- after 30 trades, an average result below the 5th percentile of the simulations;
- the approval is older than six months (re-validate).

Any of these sends the strategy back to paper and sends an urgent notification. Nothing is closed: open trades
keep their stops and targets.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime

import numpy as np

from app.journal.notify import Kind, Notifier
from app.journal.trades import TradeJournal
from app.lab import stats
from app.lab.registry import Approval, ApprovalStatus, LabRegistry
from app.lab.validation import PaperTrade, sync_status
from app.strategies.status import StatusStore

MIN_TRADES_FOR_AVERAGE = 30


def live_trades(journal: TradeJournal, approval: Approval, venue: str = "live") -> list[PaperTrade]:
    """Closed trades of this strategy on the approved markets since it was approved, from the journal."""
    from app.domain.symbols import canonical_symbol

    want = set(approval.symbols)
    out = []
    for t in journal.trades(start=approval.validated_at):
        if t.strategy != approval.strategy or canonical_symbol(t.symbol) not in want:
            continue
        if t.tags.get("venue", "live") != venue:
            continue
        out.append(PaperTrade(t.closed_at, float(t.net), float(t.planned_risk) if t.planned_risk else None))
    return out


def breach(approval: Approval, trades: Iterable[PaperTrade]) -> str | None:
    """Why live results fall outside what the backtest made likely, or None."""
    rs = np.array([t.net / t.risk for t in trades if t.risk], float)
    if rs.size == 0:
        return None
    oos = np.asarray(approval.metrics.get("oos_r") or [], float)
    if oos.size == 0:
        return None
    band = stats.bootstrap_bands(oos, int(rs.size))
    dd = stats.drawdown_r(rs)
    expected = float(approval.metrics.get("expected_drawdown_r") or 0.0)
    if dd > band["dd_p95"]:
        return (f"Live drawdown {dd:.1f} R is deeper than 95% of simulated runs of {rs.size} trades "
                f"({band['dd_p95']:.1f} R).")  # fmt: skip
    if expected > 0 and dd >= 2 * expected:
        return f"Live drawdown {dd:.1f} R is twice the {expected:.1f} R the walk-forward test showed."
    if rs.size >= MIN_TRADES_FOR_AVERAGE and float(rs.mean()) < band["mean_p5"]:
        return (f"After {rs.size} trades the average is {rs.mean():+.2f} R, below the backtest's 5th percentile "
                f"({band['mean_p5']:+.2f} R).")  # fmt: skip
    return None


class ApprovalMonitor:
    def __init__(self, registry: LabRegistry, status: StatusStore, journal: TradeJournal,
                 notifier: Notifier | None = None) -> None:  # fmt: skip
        self.registry, self.status, self.journal, self.notifier = registry, status, journal, notifier

    def check(self, now: datetime | None = None) -> list[tuple[str, str]]:
        """Downgrade approvals whose live results broke the promise. Returns (approval key, reason) pairs."""
        now = now or datetime.now(UTC)
        out = []
        for a in self.registry.approvals():
            if a.status is not ApprovalStatus.APPROVED:
                continue
            reason = (
                "Approval is six months old: re-validate it."
                if a.expires <= now
                else breach(a, live_trades(self.journal, a))
            )
            if reason is None:
                continue
            self.registry.set_status(a.key, ApprovalStatus.PAPER, reason)
            sync_status(self.registry, self.status, a.strategy, now)
            out.append((a.key, reason))
            if self.notifier is not None:
                self.notifier.notify(Kind.STRATEGY_PAUSED, f"{a.strategy} is back on paper", reason, at=now)
        return out
