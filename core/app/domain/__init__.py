"""Shared domain vocabulary (task T01)."""

from .goals import AfterPlan, Direction, Objective, TradePlanRequest, UserGoal
from .market import Bar, Quote, Timeframe
from .money import D, FxConverter, StaticFxConverter, floor_to_step, price_round, uuid7
from .permissions import AutonomyLevel, Permissions
from .risk import HARD_MAX_RISK_PER_TRADE, RiskSettings, beginner_settings, max_open_trades_text
from .signals import EvidenceGrade, ProbEstimate, Signal
from .sizing import (
    SizingResult,
    lots_for_risk,
    lots_valid,
    margin_required,
    money_at_risk,
    price_pnl,
    value_per_price_unit,
)
from .symbols import AssetClass, SwapMode, SymbolSpec, TradingHours, canonical_symbol
from .trading import (
    AccountState,
    CloseReason,
    Deal,
    DealKind,
    ErrorCode,
    Order,
    OrderAck,
    OrderIntent,
    OrderStatus,
    OrderType,
    Position,
    PositionMode,
    Side,
)

__all__ = [
    "HARD_MAX_RISK_PER_TRADE",
    "AccountState",
    "AfterPlan",
    "AssetClass",
    "AutonomyLevel",
    "Bar",
    "CloseReason",
    "D",
    "Deal",
    "DealKind",
    "Direction",
    "ErrorCode",
    "EvidenceGrade",
    "FxConverter",
    "Objective",
    "Order",
    "OrderAck",
    "OrderIntent",
    "OrderStatus",
    "OrderType",
    "Permissions",
    "Position",
    "PositionMode",
    "ProbEstimate",
    "Quote",
    "RiskSettings",
    "Side",
    "Signal",
    "SizingResult",
    "StaticFxConverter",
    "SwapMode",
    "SymbolSpec",
    "Timeframe",
    "TradePlanRequest",
    "TradingHours",
    "UserGoal",
    "beginner_settings",
    "canonical_symbol",
    "floor_to_step",
    "lots_for_risk",
    "lots_valid",
    "margin_required",
    "max_open_trades_text",
    "money_at_risk",
    "price_pnl",
    "price_round",
    "uuid7",
    "value_per_price_unit",
]
