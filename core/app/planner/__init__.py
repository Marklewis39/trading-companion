"""Trade Planner and pre-trade simulation (T28): the app's main flow."""

from .fill import FilledPlan, PlanContext, StrategyHint, fill, timeframe_for
from .journal import JournalRow, PlanJournal
from .montecarlo import BarReturns, SimResult, TradeSpec, historical_base_rate, simulate, wilson
from .planner import (
    Planner,
    PlannerOptions,
    SimSummary,
    Suggestion,
    TradePlan,
    Verdict,
    confirmation_text,
    send,
    stale_reason,
)

__all__ = [
    "BarReturns",
    "FilledPlan",
    "JournalRow",
    "PlanContext",
    "PlanJournal",
    "Planner",
    "PlannerOptions",
    "SimResult",
    "SimSummary",
    "StrategyHint",
    "Suggestion",
    "TradePlan",
    "TradeSpec",
    "Verdict",
    "confirmation_text",
    "fill",
    "historical_base_rate",
    "send",
    "simulate",
    "stale_reason",
    "timeframe_for",
    "wilson",
]
