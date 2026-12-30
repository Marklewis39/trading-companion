"""Strategy framework (T12): declarative strategies that read closed bars and emit Signals.

Rules every strategy follows:

* **Pure**: no I/O, no clock, no unseeded randomness. Same bars in, same signals out.
* **No look-ahead**: a strategy only sees ``StrategyContext`` at bar ``t``; every accessor is cut at ``t``.
* **No sizing**: a signal carries entry, stop and targets as prices; the risk manager decides the size.
* **Explains itself**: every condition that fired adds a plain sentence to ``rationale``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, Field

from app.analysis.features import fmt
from app.domain.signals import ProbEstimate

Grade = Literal["strong", "moderate", "experimental"]
Kind = Literal["strategy", "filter", "control"]
OrderKind = Literal["market", "limit", "stop"]
ANY_REGIME: frozenset[str] = frozenset(
    {"trend", "range", "unclear", "chaotic"}
)  # declared "works in any regime"
GRADE_WEIGHT: dict[str, float] = {"strong": 1.0, "moderate": 0.8, "experimental": 0.6}


# ---------------------------------------------------------------- parameters


@dataclass(frozen=True)
class Param:
    """One tunable setting with the range T14 may test it over."""

    name: str
    default: Any
    low: float | None = None
    high: float | None = None
    choices: tuple[Any, ...] = ()
    help: str = ""

    def check(self, v: Any) -> Any:
        if self.choices:
            if v not in self.choices:
                raise ValueError(f"{self.name} must be one of {self.choices}, got {v!r}")
            return v
        if isinstance(self.default, bool):
            if not isinstance(v, bool):
                raise ValueError(f"{self.name} must be true or false")
            return v
        if isinstance(self.default, (int, float)):
            if (self.low is not None and v < self.low) or (self.high is not None and v > self.high):
                raise ValueError(f"{self.name} must be between {self.low} and {self.high}, got {v}")
            return type(self.default)(v)
        return v


def resolve(space: tuple[Param, ...], overrides: dict[str, Any]) -> dict[str, Any]:
    names = {p.name for p in space}
    unknown = set(overrides) - names
    if unknown:
        raise ValueError(f"unknown parameter(s): {', '.join(sorted(unknown))}")
    return {p.name: p.check(overrides[p.name]) if p.name in overrides else p.default for p in space}


# ---------------------------------------------------------------- signals


class Signal(BaseModel):
    """A trade idea at one closed bar. Prices are floats here; ``to_request`` turns them into a TradeRequest."""

    strategy_id: str
    strategy_name: str
    symbol: str
    timeframe: str
    kind: Literal["entry", "exit"] = "entry"
    side: Literal["buy", "sell"]
    at: int  # bar index the signal was made on (all of its inputs closed by then)
    time: datetime | None = None  # close time of that bar
    entry: float  # reference price: close of the bar for market orders, else the order price
    order_type: OrderKind = "market"
    stop: float | None = None
    targets: list[float] = Field(default_factory=list)
    confidence: float = Field(
        default=0.5, ge=0, le=1
    )  # how well the setup matches its rules, not a probability (the ensemble weighs it; users see p_win)
    rationale: list[str] = Field(default_factory=list)
    exit_plan: str = ""
    expires_bars: int | None = None  # pending orders: cancel after this many bars
    grade: Grade = "experimental"
    family: str = ""
    meta: dict[str, Any] = Field(default_factory=dict)
    p_win: ProbEstimate | None = None  # T27: calibrated chance it makes money after costs, with its interval
    skip_reason: str = ""  # T27: set when even the cautious estimate is below breakeven after costs

    @property
    def direction(self) -> int:
        return 1 if self.side == "buy" else -1

    @property
    def risk(self) -> float | None:
        return None if self.stop is None else abs(self.entry - self.stop)

    def r_multiple(self, price: float) -> float | None:
        r = self.risk
        return None if not r else (price - self.entry) * self.direction / r


class Rationale:
    """Collects the conditions that fired. ``check`` returns the condition so rules read as one line each:

    ``if not why.check(close > high55, f"Price closed above the 55-bar high ({...})"): return []``
    """

    def __init__(self) -> None:
        self.lines: list[str] = []

    def check(self, cond: bool | Any, text: str) -> bool:
        ok = bool(cond)
        if ok:
            self.lines.append(text)
        return ok

    def note(self, text: str) -> None:
        self.lines.append(text)


# ---------------------------------------------------------------- strategy


@dataclass
class VirtualTrade:
    """The runner's own record of a strategy's last idea (fills at the signal price, stop/target on later bars).
    Lets a strategy know whether it is "in" a trade and how its last one ended. It is not the account."""

    signal: Signal
    opened_at: int
    filled: bool = True
    closed_at: int | None = None
    exit_price: float | None = None
    reason: str = ""

    @property
    def side(self) -> int:
        return self.signal.direction

    @property
    def win(self) -> bool | None:
        if self.exit_price is None or not self.filled:
            return None
        return (self.exit_price - self.signal.entry) * self.side > 0


class Strategy:
    """Base class. Subclasses set the class attributes and implement ``on_bar``."""

    id: ClassVar[str]
    version: ClassVar[str] = "1"
    name: ClassVar[str]
    description: ClassVar[str]
    evidence_grade: ClassVar[Grade] = "experimental"
    family: ClassVar[str] = ""  # strategies of one family count once in the ensemble (correlated)
    kind: ClassVar[Kind] = "strategy"
    asset_classes: ClassVar[frozenset[str]] = frozenset()  # empty = any
    timeframes: ClassVar[frozenset[str]] = frozenset()  # empty = any
    suitable_regimes: ClassVar[frozenset[str]] = frozenset()  # empty = any (see regime.allows)
    params: ClassVar[tuple[Param, ...]] = ()
    expectation: ClassVar[str] = ""  # what a user should expect (win rate, drawdowns)

    def __init__(self, **overrides: Any) -> None:
        self.p = resolve(self.params, overrides)

    def warmup(self) -> int:
        return 50

    def applies(self, asset_class: str | None, timeframe: str) -> bool:
        ok_ac = not self.asset_classes or asset_class is None or asset_class in self.asset_classes
        return ok_ac and (not self.timeframes or timeframe in self.timeframes)

    def on_bar(
        self, ctx: Any
    ) -> list[Signal]:  # ctx: StrategyContext (typed loosely to avoid an import cycle)
        raise NotImplementedError

    def close_by(self, signalled: datetime) -> datetime | None:
        """When a trade from this signal is over by the clock; None when only prices end it. Must match ``on_bar``: the
        MT5 trade guard closes at this time if the app could not."""
        return None

    # helpers -------------------------------------------------------------

    def entry(self, ctx: Any, side: int, *, stop: float | None, targets: list[float] | None = None,
              why: Rationale, confidence: float, price: float | None = None, order_type: OrderKind = "market",
              expires: int | None = None, exit_plan: str = "", **meta: Any) -> Signal:  # fmt: skip
        f = ctx.f
        return Signal(strategy_id=self.id, strategy_name=self.name, symbol=f.symbol, timeframe=f.timeframe,
                      side="buy" if side > 0 else "sell", at=ctx.t, time=ctx.time,
                      entry=float(ctx.close if price is None else price), order_type=order_type,
                      stop=None if stop is None else float(stop), targets=[float(x) for x in (targets or [])],
                      confidence=round(min(max(confidence, 0.0), 1.0), 3), rationale=list(why.lines),
                      exit_plan=exit_plan, expires_bars=expires, grade=self.evidence_grade, family=self.family,
                      meta=meta)  # fmt: skip

    def exit(self, ctx: Any, why: Rationale) -> Signal:
        tr = ctx.trade
        side = "sell" if tr is not None and tr.side > 0 else "buy"
        return Signal(strategy_id=self.id, strategy_name=self.name, symbol=ctx.f.symbol, timeframe=ctx.f.timeframe,
                      kind="exit", side=side, at=ctx.t, time=ctx.time, entry=float(ctx.close),
                      rationale=list(why.lines), grade=self.evidence_grade, family=self.family)  # fmt: skip

    def px(self, ctx: Any, v: float) -> str:
        return fmt(v, ctx.f.digits)

    @classmethod
    def info(cls) -> dict[str, Any]:
        return {"id": cls.id, "version": cls.version, "name": cls.name, "description": cls.description,
                "grade": cls.evidence_grade, "family": cls.family, "kind": cls.kind,
                "asset_classes": sorted(cls.asset_classes), "timeframes": sorted(cls.timeframes),
                "regimes": sorted(cls.suitable_regimes), "expectation": cls.expectation,
                "params": [{"name": p.name, "default": p.default, "low": p.low, "high": p.high,
                            "choices": list(p.choices), "help": p.help} for p in cls.params]}  # fmt: skip


@dataclass
class RunResult:
    signals: list[Signal] = field(default_factory=list)
    skipped_regime: int = 0  # entries dropped because the regime didn't suit the strategy
    trades: list[VirtualTrade] = field(default_factory=list)
