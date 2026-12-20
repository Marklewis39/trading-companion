"""Risk settings with evidence-based defaults (knowledge base: recommended defaults; task T16)."""

from __future__ import annotations

from decimal import Decimal

from pydantic import Field, model_validator

from .base import DomainModel

HARD_MAX_RISK_PER_TRADE = Decimal("0.02")  # non-overridable cap (2% of capital)


class RiskSettings(DomainModel):
    """Fractions are of account equity (or of the plan's capital in the Trade Planner)."""

    risk_per_trade: Decimal = Field(default=Decimal("0.005"), gt=0)
    max_portfolio_heat: Decimal = Field(default=Decimal("0.03"), gt=0, le=Decimal("0.10"))
    max_cluster_heat: Decimal = Field(
        default=Decimal("0.015"), gt=0, description="correlated group (rho > 0.7)"
    )
    correlation_threshold: float = Field(default=0.7, gt=0, lt=1)
    daily_loss_lock: Decimal = Field(default=Decimal("0.03"), gt=0, le=Decimal("0.10"))
    weekly_loss_lock: Decimal = Field(default=Decimal("0.06"), gt=0)
    max_drawdown_halt: Decimal = Field(default=Decimal("0.15"), gt=0, le=Decimal("0.50"))
    max_open_positions: int = Field(default=5, ge=1, le=50)
    max_trades_per_day: int = Field(default=6, ge=1, le=100)
    max_losses_per_day: int = Field(default=3, ge=1)
    cooldown_after_losses: int = Field(default=2, ge=1, description="consecutive losses before cooldown")
    cooldown_minutes: int = Field(default=60, ge=0)
    min_reward_risk: Decimal = Field(default=Decimal("1.5"), ge=1, le=10)
    max_cost_to_reward: Decimal = Field(default=Decimal("0.25"), gt=0, le=Decimal("0.5"))
    max_spread_to_stop: Decimal = Field(default=Decimal("0.15"), gt=0, le=Decimal("0.5"))
    min_stop_pct: Decimal = Field(default=Decimal("0.0005"), gt=0)
    max_stop_pct: Decimal = Field(default=Decimal("0.05"), gt=0)
    max_stop_pct_crypto: Decimal = Field(default=Decimal("0.10"), gt=0)
    min_stop_spreads: Decimal = Field(default=Decimal("3"), ge=1, description="stop >= N x spread")
    min_stop_pips: Decimal = Field(default=Decimal("2"), ge=0)
    min_stop_atr: Decimal = Field(default=Decimal("0.5"), ge=0, description="stop >= N x ATR(14): noise")
    max_stop_atr: Decimal = Field(default=Decimal("5"), gt=0)
    spread_backstop_multiple: Decimal = Field(default=Decimal("3"), gt=1, description="vs rolling median")
    max_margin_share: Decimal = Field(default=Decimal("0.30"), gt=0, le=1, description="of free margin")
    min_margin_level_pct: Decimal = Field(default=Decimal("300"), ge=100)
    require_stops: bool = True
    step_down_after_losses: int = Field(default=2, ge=1, description="halve risk after N losses in a row")
    max_quality_multiplier: Decimal = Field(default=Decimal("1.5"), ge=1, le=2)
    stop_discipline_r: Decimal = Field(default=Decimal("-1.1"), lt=-1)
    weekend_flatten: bool = False
    news_block_tier1_before_min: int = Field(default=30, ge=0)
    news_block_tier1_after_min: int = Field(default=30, ge=0)

    @model_validator(mode="after")
    def _check(self) -> RiskSettings:
        if self.risk_per_trade > HARD_MAX_RISK_PER_TRADE:
            raise ValueError(
                f"risk per trade {self.risk_per_trade:.2%} is above the hard cap of "
                f"{HARD_MAX_RISK_PER_TRADE:.0%}; the app never allows more"
            )
        if self.min_stop_pct >= self.max_stop_pct:
            raise ValueError("min_stop_pct must be below max_stop_pct")
        if self.min_stop_atr >= self.max_stop_atr:
            raise ValueError("min_stop_atr must be below max_stop_atr")
        if self.weekly_loss_lock < self.daily_loss_lock:
            raise ValueError("weekly loss lock must be at least the daily lock")
        return self


def beginner_settings() -> RiskSettings:
    """Beginner preset: 0.25% risk, at most 2 trades a day (D1/H4 only is enforced by the strategy layer)."""
    return RiskSettings(risk_per_trade=Decimal("0.0025"), max_trades_per_day=2, max_open_positions=2)


def max_open_trades_text(s: RiskSettings) -> str:
    n = int(s.max_portfolio_heat / s.risk_per_trade)
    return (
        f"With {s.risk_per_trade:.2%} per trade and a {s.max_portfolio_heat:.1%} total cap you can hold "
        f"{n} trade{'s' if n != 1 else ''} at once (limit {s.max_open_positions})."
    )
