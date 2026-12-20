"""Monte Carlo goal planner (T15): capital, target, horizon, loss limit and objective in; odds, ranges and the
risk per trade that best serves the objective out."""

from .explain import DISCLAIMER, plan_goal
from .feasibility import Feasibility, feasibility, ruin_demo, sanity_check
from .models import Objective, UserGoal
from .montecarlo import GoalSim, RiskStats, Stress, TradeSource, simulate_goal
from .optimizer import GRID, Sizing, optimise

__all__ = [
    "DISCLAIMER",
    "GRID",
    "Feasibility",
    "GoalSim",
    "Objective",
    "RiskStats",
    "Sizing",
    "Stress",
    "TradeSource",
    "UserGoal",
    "feasibility",
    "optimise",
    "plan_goal",
    "ruin_demo",
    "sanity_check",
    "simulate_goal",
]
