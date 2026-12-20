"""What the user has allowed the app to do (ARCHITECTURE section 6)."""

from __future__ import annotations

from enum import StrEnum

from .base import DomainModel


class AutonomyLevel(StrEnum):
    """Progressive autonomy. Each level includes the ones before it."""

    PAPER = "paper"  # simulated money only
    SUGGEST = "suggest"  # ideas and plans, user trades by hand
    APPROVE = "approve"  # app places trades after the user confirms each one
    AUTO = "auto"  # app trades within limits without asking

    @property
    def rank(self) -> int:
        return _RANK[self]

    def allows(self, needed: AutonomyLevel) -> bool:
        return self.rank >= needed.rank


_RANK = {AutonomyLevel.PAPER: 0, AutonomyLevel.SUGGEST: 1, AutonomyLevel.APPROVE: 2, AutonomyLevel.AUTO: 3}


class Permissions(DomainModel):
    """Per connected account. Withdrawals are never possible and therefore not represented."""

    account_id: str
    read_market_data: bool = True
    read_account: bool = False
    autonomy: AutonomyLevel = AutonomyLevel.PAPER
    copy_traders: bool = False

    @property
    def can_place_live_orders(self) -> bool:
        return self.read_account and self.autonomy.allows(AutonomyLevel.APPROVE)

    @property
    def needs_confirmation(self) -> bool:
        return self.autonomy is not AutonomyLevel.AUTO
