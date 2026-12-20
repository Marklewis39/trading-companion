"""Shared types for chart-reading features (T10): detections, zones and their evidence grades.

Every detector returns ``Detection`` objects that are **known at a bar close** (``at``) and use only bars up to and
including ``at``. Later events (price coming back into a zone, closing through it) are stored as the bar where they
happened (``touched_at``, ``broken_at``), so the state of a detection *as of* any bar can be rebuilt without lookahead:
``d.as_of(t)``. That is what the replay (non-repaint) tests check.

Most of these features have weak or unproven edge on their own (knowledge base: "Patterns & reliability"), so each
carries an evidence grade and they are used as context and as strategy inputs, never as trade rules by themselves.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any


class Grade(StrEnum):
    CONTEXT = "context"  # describes the chart (swings, levels); not a signal
    WEAK = "weak"  # tested in studies: edge small or near the base rate
    EXPERIMENTAL = "experimental"  # popular, little independent evidence


@dataclass(frozen=True)
class Evidence:
    grade: Grade
    name: str  # plain name shown to users
    rule: str  # the exact definition the bot uses, so users see what it means


EVIDENCE: dict[str, Evidence] = {
    "swing_high": Evidence(
        Grade.CONTEXT, "Swing high", "High is the highest of the k bars on each side; known k bars later"
    ),
    "swing_low": Evidence(
        Grade.CONTEXT, "Swing low", "Low is the lowest of the k bars on each side; known k bars later"
    ),
    "zigzag_high": Evidence(Grade.CONTEXT, "ZigZag top", "Highest point before price fell 2 x ATR from it"),
    "zigzag_low": Evidence(Grade.CONTEXT, "ZigZag bottom", "Lowest point before price rose 2 x ATR from it"),
    "HH": Evidence(Grade.CONTEXT, "Higher high", "Swing high above the previous swing high"),
    "LH": Evidence(Grade.CONTEXT, "Lower high", "Swing high below the previous swing high"),
    "HL": Evidence(Grade.CONTEXT, "Higher low", "Swing low above the previous swing low"),
    "LL": Evidence(Grade.CONTEXT, "Lower low", "Swing low below the previous swing low"),
    "bos": Evidence(
        Grade.EXPERIMENTAL, "Break of structure", "Close beyond the last swing in the trend's direction"
    ),
    "choch": Evidence(
        Grade.EXPERIMENTAL, "Change of character", "First close beyond the last swing against the trend"
    ),
    "fvg": Evidence(
        Grade.EXPERIMENTAL, "Fair value gap", "Candle 3's low above candle 1's high (bullish), or mirror"
    ),
    "order_block": Evidence(
        Grade.EXPERIMENTAL, "Order block", "Last opposite-colour candle before the move that broke structure"
    ),
    "flip_zone": Evidence(
        Grade.EXPERIMENTAL,
        "Flip zone",
        "Demand that broke structure after a supply zone failed, held by a higher low (or mirror)",
    ),
    "inducement": Evidence(
        Grade.EXPERIMENTAL, "Inducement", "Small swing inside a pullback just before an unused zone"
    ),
    "liquidity": Evidence(
        Grade.EXPERIMENTAL, "Equal highs/lows", "Two or more swing highs (lows) within 0.1 x ATR(200)"
    ),
    "sweep": Evidence(
        Grade.EXPERIMENTAL, "Liquidity sweep", "Wick beyond equal highs/lows, then a close back inside"
    ),
    "engulfing": Evidence(
        Grade.WEAK, "Engulfing candle", "Body opposite in colour to the previous one and covering its body"
    ),
    "engulfing_fx": Evidence(
        Grade.WEAK,
        "Engulfing (FX variant)",
        "Colour change and a bigger body than the previous candle; wicks ignored",
    ),
    "pin_bar": Evidence(
        Grade.WEAK,
        "Pin bar",
        "One wick at least 2 x the body, body in the top (bottom) third, range at least 0.5 x ATR",
    ),
    "candle_382": Evidence(
        Grade.WEAK, "38.2% candle", "Whole body above (below) the 38.2% level of the candle's own range"
    ),
    "doji": Evidence(Grade.WEAK, "Doji", "Body at most 10% of the candle's range"),
    "inside_bar": Evidence(Grade.WEAK, "Inside bar", "High and low inside the previous candle's range"),
    "harami": Evidence(
        Grade.WEAK, "Harami", "Small opposite body inside a large previous body (at least 0.5 x ATR)"
    ),
    "morning_star": Evidence(
        Grade.WEAK,
        "Morning star",
        "Big down candle, small candle, up candle closing above the first body's middle",
    ),
    "evening_star": Evidence(
        Grade.WEAK,
        "Evening star",
        "Big up candle, small candle, down candle closing below the first body's middle",
    ),
    "three_soldiers": Evidence(
        Grade.WEAK, "Three white soldiers", "Three up candles, each closing higher, bodies at least 0.5 x ATR"
    ),
    "three_crows": Evidence(
        Grade.WEAK, "Three black crows", "Three down candles, each closing lower, bodies at least 0.5 x ATR"
    ),
    "marubozu": Evidence(Grade.WEAK, "Marubozu", "Body at least 90% of the range, range at least 1 x ATR"),
    "close_beyond": Evidence(
        Grade.WEAK, "Close beyond", "Close above the previous high (buy) or below the previous low (sell)"
    ),
    "double_top": Evidence(
        Grade.WEAK,
        "Double top",
        "Two highs within 0.5 x ATR, at least 10 bars apart, then a close below the low between them",
    ),
    "double_bottom": Evidence(
        Grade.WEAK,
        "Double bottom",
        "Two lows within 0.5 x ATR, at least 10 bars apart, then a close above the high between them",
    ),
    "head_shoulders": Evidence(
        Grade.WEAK,
        "Head and shoulders",
        "Three highs, the middle one highest, then a close below the neckline",
    ),
    "inverse_head_shoulders": Evidence(
        Grade.WEAK,
        "Inverse head and shoulders",
        "Three lows, the middle one lowest, then a close above the neckline",
    ),
    "triangle": Evidence(Grade.WEAK, "Triangle", "Lines through recent swing highs and lows that converge"),
    "wedge": Evidence(
        Grade.WEAK, "Wedge", "Lines through swing highs and lows that both slope the same way and converge"
    ),
    "rectangle": Evidence(Grade.WEAK, "Rectangle", "Flat lines through recent swing highs and lows"),
    "flag": Evidence(
        Grade.WEAK,
        "Flag",
        "Sharp move of at least 3 x ATR, a tight pullback, then a close beyond the pullback",
    ),
    "spring": Evidence(
        Grade.EXPERIMENTAL,
        "Wyckoff spring",
        "Dip below the range low, close back inside, volume above its 20-bar average",
    ),
    "upthrust": Evidence(
        Grade.EXPERIMENTAL,
        "Wyckoff upthrust",
        "Push above the range high, close back inside, volume above its 20-bar average",
    ),
    "rsi_divergence": Evidence(
        Grade.WEAK, "RSI divergence", "Price makes a higher high while RSI(14) makes a lower high (or mirror)"
    ),
}


@dataclass(frozen=True)
class Detection:
    """One thing seen on the chart.

    ``at`` is the bar whose close made it known; ``start`` the first bar it involves (e.g. the swing's own bar).
    ``direction``: +1 bullish, -1 bearish, 0 neither. ``top``/``bottom`` are set for zones.
    """

    kind: str
    direction: int
    at: int
    start: int
    price: float
    text: str
    top: float | None = None
    bottom: float | None = None
    touched_at: int | None = None  # first bar that traded back into the zone (mitigated)
    broken_at: int | None = None  # first bar that closed through it (invalid / filled)
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def grade(self) -> Grade:
        e = EVIDENCE.get(self.kind)
        return e.grade if e else Grade.EXPERIMENTAL

    def as_of(self, t: int) -> Detection | None:
        """What was known at the close of bar ``t``: None before it was detected, later events cleared."""
        if self.at > t:
            return None
        touched = self.touched_at if self.touched_at is not None and self.touched_at <= t else None
        broken = self.broken_at if self.broken_at is not None and self.broken_at <= t else None
        if touched == self.touched_at and broken == self.broken_at:
            return self
        return replace(self, touched_at=touched, broken_at=broken)

    def fresh(self, t: int) -> bool:
        d = self.as_of(t)
        return d is not None and d.touched_at is None and d.broken_at is None


@dataclass(frozen=True)
class Zone:
    """A price band worth watching at one moment (support, resistance, round number, prior day high...)."""

    kind: str
    bottom: float
    top: float
    strength: float
    touches: int
    text: str

    @property
    def mid(self) -> float:
        return (self.bottom + self.top) / 2

    def overlay(self) -> dict[str, Any]:
        """The ``zones`` entry the MT5 overlay indicator draws as a box."""
        return {"from": self.bottom, "to": self.top, "kind": self.text}


def fmt(price: float, digits: int) -> str:
    return f"{price:,.{digits}f}"
