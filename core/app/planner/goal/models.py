"""Inputs of the Monte Carlo goal planner (T15)."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum

from pydantic import Field

from app.domain.base import DomainModel


class Objective(StrEnum):
    MAX_PROFIT = "max_profit"
    BEST_BALANCE = "best_balance"
    HIT_TARGET = "hit_target"
    SAFEST = "safest"


class UserGoal(DomainModel):
    """What the user wants: e.g. +20% in 180 days on 1,000 without ever losing more than 10%."""

    capital: Decimal = Field(gt=0)
    target: float = Field(gt=0, le=10, description="Profit target as a fraction: 0.2 = +20%")
    horizon_days: int = Field(ge=1, le=3650)
    max_loss: float = Field(gt=0, lt=1, description="Account-level loss limit as a fraction: 0.1 = -10%")
    objective: Objective = Objective.BEST_BALANCE
    strategies: list[str] = Field(min_length=1, max_length=8)
    risk_cap: float = Field(default=0.02, gt=0, le=0.02, description="Highest risk per trade allowed")
    current_risk: float | None = Field(default=None, gt=0, le=0.02, description="The user's risk setting now")
    paths: int = Field(default=5_000, ge=500, le=20_000)
    precise: bool = False  # 10,000 paths
    seed: int = 0

    @property
    def n_paths(self) -> int:
        return max(self.paths, 10_000) if self.precise else self.paths
