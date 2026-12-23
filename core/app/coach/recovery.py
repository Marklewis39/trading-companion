"""Recovery sizing, a strategy the bot recommends and the user may ignore: after two losses in a row, risk half as
much per trade until the money lost in that run is earned back, then return to the normal risk.

This is advice only. The risk manager's own step-down (half risk while the losing streak lasts) is separate, always
on, and ends at the first win; this advice lasts until the loss is recovered. Smaller trades do not improve the odds
of winning: they keep a bad run small, and earning the money back takes longer.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.journal.trades import TradeRecord

AFTER_LOSSES = 2
LOOKBACK_DAYS = 90


@dataclass(frozen=True)
class Recovery:
    losses: int  # losing trades in a row when the advice started or, if longer, now
    to_recover: Decimal  # account currency
    normal: Decimal  # fraction of the account
    advised: Decimal

    def to_dict(self, currency: str) -> dict[str, Any]:
        return {"losses": self.losses, "to_recover": f"{self.to_recover:.2f}", "currency": currency,
                "normal_risk": float(self.normal), "advised_risk": float(self.advised),
                "text": f"You had {self.losses} losses in a row. Suggestion: risk {float(self.advised * 100):.3g}% per trade "
                        f"instead of {float(self.normal * 100):.3g}% until you have earned back {self.to_recover:.2f} "
                        f"{currency}. This keeps a bad run small, but earning it back takes longer."}  # fmt: skip


def recovery(trades: Sequence[TradeRecord], risk: Decimal) -> Recovery | None:
    """The advice for the next trade, or None when there is no unrecovered losing run in these trades."""
    total = before_run = Decimal(0)  # running result, and what it was before the current losing run
    streak = worst = 0
    active = False
    for t in sorted(trades, key=lambda t: t.closed_at):
        if t.net < 0:
            if streak == 0 and not active:
                before_run = total
            streak += 1
        elif t.net > 0:
            streak = 0
        total += t.net
        if streak >= AFTER_LOSSES:
            active, worst = True, max(worst, streak)
        if active and total >= before_run:
            active, worst = False, 0
    return Recovery(worst, before_run - total, risk, risk / 2) if active else None
