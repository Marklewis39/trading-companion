"""Strategy framework and library (T12)."""

from app.strategies.base import Param, Rationale, RunResult, Signal, Strategy, VirtualTrade
from app.strategies.context import Features, StrategyContext
from app.strategies.ensemble import Recommendation, combine
from app.strategies.registry import REGISTRY, STRATEGIES, card, catalog, evaluate, is_strategy
from app.strategies.rules import TEMPLATES, RuleStrategy, compile_plan
from app.strategies.runner import latest, run
from app.strategies.status import Status, StatusStore

__all__ = [
    "REGISTRY",
    "STRATEGIES",
    "TEMPLATES",
    "Features",
    "Param",
    "Rationale",
    "Recommendation",
    "RuleStrategy",
    "RunResult",
    "Signal",
    "Status",
    "StatusStore",
    "Strategy",
    "StrategyContext",
    "VirtualTrade",
    "card",
    "catalog",
    "combine",
    "compile_plan",
    "evaluate",
    "is_strategy",
    "latest",
    "run",
]
