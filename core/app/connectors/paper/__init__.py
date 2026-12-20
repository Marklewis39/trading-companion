"""Simulated broker used for paper trading, backtests and tests."""

from app.connectors.registry import register

from .broker import PaperBroker, PaperConfig, PaperState, SqliteStateStore
from .mirror import LivePaperBroker

register("paper")(PaperBroker)

__all__ = ["LivePaperBroker", "PaperBroker", "PaperConfig", "PaperState", "SqliteStateStore"]
