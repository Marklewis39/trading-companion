"""All built-in strategies, their cards, and the per-symbol "what do the strategies say" evaluation."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.strategies.base import Signal, Strategy
from app.strategies.context import Features
from app.strategies.ensemble import Recommendation, combine
from app.strategies.library.institutional import LateDayMomentum, MultiSpeedTrend
from app.strategies.library.intraday import OpeningRangeBreakout, OpeningRangeGap
from app.strategies.library.news import PostReleaseContinuation, PostReleaseFade, PreFomcDrift
from app.strategies.library.price_action import BreakoutRetest, CandleAtLevel, PullbackContinuation
from app.strategies.library.reversion import BollingerReversion, ConnorsRsi2, WeakClose
from app.strategies.library.smc import FiveBoxPlan, IctSetup
from app.strategies.library.trend import (
    CarryTilt,
    CryptoTrend,
    MaPullback,
    TimeSeriesMomentum,
    TurtleBreakout,
)
from app.strategies.runner import latest
from app.strategies.status import Status, StatusStore

log = logging.getLogger(__name__)
CARDS = Path(__file__).parent / "cards"
STRATEGIES: tuple[type[Strategy], ...] = (
    TurtleBreakout, TimeSeriesMomentum, MaPullback, ConnorsRsi2, BollingerReversion, OpeningRangeBreakout,
    OpeningRangeGap,
    CarryTilt, IctSetup, CandleAtLevel, PullbackContinuation, BreakoutRetest, FiveBoxPlan,
    PostReleaseContinuation, PostReleaseFade, PreFomcDrift, MultiSpeedTrend, LateDayMomentum,
    CryptoTrend, WeakClose,
)  # fmt: skip
REGISTRY: dict[str, type[Strategy]] = {s.id: s for s in STRATEGIES}


def card(strategy_id: str) -> str:
    p = CARDS / f"{strategy_id}.md"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def default_status(cls: type[Strategy]) -> Status:
    return Status.CONTROL if cls.kind == "control" else Status.PAPER


def catalog(store: StatusStore | None = None) -> list[dict[str, Any]]:
    out = []
    for cls in STRATEGIES:
        st = store.get(cls.id, default_status(cls)) if store else default_status(cls)
        out.append(cls.info() | {"status": st.value, "card": card(cls.id)})
    return out


def is_strategy(strategy_id: str | None) -> bool:
    return strategy_id is not None and (strategy_id in REGISTRY or strategy_id.startswith("user:"))


def evaluate(f: Features, *, within: int = 1, swap: tuple[float, float] | None = None,
             skip: tuple[str, ...] = ()) -> tuple[list[Signal], Recommendation]:  # fmt: skip
    """Run every strategy that suits this market and timeframe; return today's entry signals and the ensemble view."""
    sigs: list[Signal] = []
    carry: CarryTilt | None = None
    for cls in STRATEGIES:
        if cls.id in skip:
            continue
        s = cls()
        if not s.applies(f.asset_class, f.timeframe):
            continue
        if isinstance(s, CarryTilt):
            carry = s
            continue
        if cls.kind == "control":
            continue
        try:
            sigs += latest(s, f, within=within)
        except Exception:  # one broken strategy must not take the plan down; its tests will show the bug
            log.exception("strategy %s failed on %s %s", cls.id, f.symbol, f.timeframe)
    if carry is not None:
        sigs = [carry.adjust(s, swap) for s in sigs]
    return sigs, combine(sigs)
