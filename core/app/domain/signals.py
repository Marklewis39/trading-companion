"""Trade ideas produced by strategies, with honest probability estimates (T27)."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from .base import DomainModel
from .market import Timeframe
from .trading import Side


class EvidenceGrade(StrEnum):
    STRONG = "strong"
    MODERATE = "moderate"
    EXPERIMENTAL = "experimental"


class ProbEstimate(DomainModel):
    """Calibrated probability that the target is reached before the stop."""

    point: float = Field(ge=0, le=1)
    low: float = Field(ge=0, le=1)
    high: float = Field(ge=0, le=1)
    n: int = Field(ge=0, description="Number of past events the estimate rests on")
    method: Literal["metalabel", "baserate", "simulation"]
    breakeven_after_costs: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _check(self) -> ProbEstimate:
        if not self.low <= self.point <= self.high:
            raise ValueError("need low <= point <= high")
        return self

    def band(self, width_pts: int = 5) -> str:
        """Plain band such as '52-57%' (rounded to ``width_pts`` points)."""
        lo = int(self.low * 100 // width_pts * width_pts)
        hi = int(-(-self.high * 100 // width_pts) * width_pts)
        return f"{lo}-{max(hi, lo + width_pts)}%"


class Signal(DomainModel):
    strategy_id: str
    symbol: str
    timeframe: Timeframe
    side: Side
    entry: Decimal | Literal["market"]
    stop: Decimal = Field(gt=0)
    targets: list[Decimal] = Field(min_length=1)
    p_win: ProbEstimate | None = None
    created_at: AwareDatetime
    expires_at: AwareDatetime
    rationale: list[str] = Field(default_factory=list)
    evidence_grade: EvidenceGrade = EvidenceGrade.EXPERIMENTAL

    @model_validator(mode="after")
    def _check(self) -> Signal:
        ref = self.entry if isinstance(self.entry, Decimal) else None
        if ref is not None:
            if self.side is Side.BUY and not (self.stop < ref < self.targets[0]):
                raise ValueError("buy signal needs stop < entry < target")
            if self.side is Side.SELL and not (self.stop > ref > self.targets[0]):
                raise ValueError("sell signal needs stop > entry > target")
        if self.expires_at <= self.created_at:
            raise ValueError("signal must expire after it is created")
        return self
