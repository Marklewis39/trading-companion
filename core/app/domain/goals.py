"""What the user asks for: account-level goals (T15) and single-trade plans (T28)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from enum import StrEnum

from pydantic import Field, field_validator

from .base import DomainModel
from .permissions import AutonomyLevel


class Objective(StrEnum):
    MAX_PROFIT = "max_profit"
    BEST_BALANCE = "best_balance"
    HIT_TARGET = "hit_target"
    SAFEST = "safest"


class Direction(StrEnum):
    AUTO = "auto"
    BUY = "buy"
    SELL = "sell"


class AfterPlan(StrEnum):
    SIMULATE_ONLY = "simulate_only"
    PAPER = "paper"
    LIVE = "live"


class UserGoal(DomainModel):
    """Account-level goal for the Monte Carlo goal planner (T15)."""

    capital: Decimal = Field(gt=0)
    target_return: float = Field(gt=0, description="0.10 = +10% over the horizon")
    horizon_days: int = Field(gt=0, le=3650)
    max_loss: float = Field(gt=0, lt=1, description="0.10 = never lose more than 10% of capital")
    objective: Objective = Objective.BEST_BALANCE
    markets: list[str] = Field(default_factory=list)
    autonomy: AutonomyLevel = AutonomyLevel.PAPER


class TradePlanRequest(DomainModel):
    """The Trade Planner form (T28): the user's four inputs plus options."""

    symbol: str
    capital: Decimal = Field(gt=0, description="Money dedicated to this trade; base for risk %")
    target_profit: Decimal = Field(gt=0, description="Money wanted from the trade after costs")
    time_limit: timedelta
    direction: Direction = Direction.AUTO
    max_risk: Decimal | None = Field(default=None, gt=0, description="Money; default from risk settings")
    after: AfterPlan = AfterPlan.SIMULATE_ONLY
    # T22: simulate an idea with its own levels (the target then sets the profit instead of target_profit)
    stop: Decimal | None = Field(
        default=None, gt=0, description="Use this stop instead of the chart-based one"
    )
    target: Decimal | None = Field(
        default=None, gt=0, description="Use this target instead of the profit wanted"
    )

    @field_validator("time_limit")
    @classmethod
    def _limit(cls, v: timedelta) -> timedelta:
        if v < timedelta(minutes=10) or v > timedelta(days=90):
            raise ValueError("time limit must be between 10 minutes and 90 days")
        return v
