"""Economic calendar events, event tiers and surprise scores (T08 part A)."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta
from enum import IntEnum, StrEnum

from pydantic import AwareDatetime, field_validator

from app.domain.base import DomainModel


class Impact(StrEnum):
    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Tier(IntEnum):
    ONE = 1  # market-moving everywhere: FOMC, NFP, US CPI, ECB/BoE/BoJ decisions
    TWO = 2  # other high-impact releases
    THREE = 3  # everything else


class EconomicEvent(DomainModel):
    source: str
    value_id: str  # the source's id for this release (one occurrence of an event)
    event_id: str  # the source's id for the indicator (same for every CPI release)
    time_utc: AwareDatetime
    country: str  # ISO code, e.g. "US", "EU"
    currency: str
    title: str
    impact: Impact
    tier: Tier = Tier.THREE
    actual: float | None = None
    forecast: float | None = None
    previous: float | None = None
    revised_previous: float | None = None
    unit: str = ""
    source_tz: str = "UTC"  # the time zone the source reported (stored times are always UTC)
    surprise: float | None = None
    z_surprise: float | None = None  # sign-normalised: positive = good for the currency

    @field_validator("time_utc")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        from datetime import UTC

        return v.astimezone(UTC)

    @property
    def short_title(self) -> str:
        """'CPI m/m' → 'CPI', 'Nonfarm Payrolls' stays."""
        t = re.sub(
            r"\s+(m/m|y/y|q/q|mom|yoy|qoq|s\.a\.|n\.s\.a\.)(\b|$)", "", self.title, flags=re.IGNORECASE
        )
        return re.sub(r"\s{2,}", " ", t).strip()

    @property
    def label(self) -> str:
        return f"{self.country} {self.short_title}"

    @property
    def released(self) -> bool:
        return self.actual is not None


# ---------------------------------------------------------------- tiers

_TIER1: dict[str, list[str]] = {
    "USD": [
        r"non[- ]?farm payrolls",
        r"^(core )?cpi\b",
        r"consumer price index",
        r"fed(eral funds)? (interest )?rate decision",
        r"fomc (statement|press conference|rate decision)",
        r"federal funds rate",
    ],
    "EUR": [
        r"ecb (interest )?rate decision",
        r"ecb (monetary policy )?press conference",
        r"deposit facility rate",
    ],
    "GBP": [r"boe (interest )?rate decision", r"bank of england .*rate"],
    "JPY": [r"boj (interest )?rate decision", r"bank of japan .*rate"],
}


def classify_tier(currency: str, title: str, impact: Impact) -> Tier:
    t = title.lower()
    if any(re.search(p, t) for p in _TIER1.get(currency, [])):
        return Tier.ONE
    return Tier.TWO if impact is Impact.HIGH else Tier.THREE


def is_fomc_press_conference(e: EconomicEvent) -> bool:
    return e.currency == "USD" and "press conference" in e.title.lower()


# ---------------------------------------------------------------- surprises

# Indicators where a HIGHER number is BAD for the currency. Everything else: higher = currency-positive
# (stronger activity, hotter inflation → higher rates, higher policy rate).
_NEGATIVE = [r"unemployment", r"jobless", r"initial claims", r"continuing claims", r"claimant count"]


def surprise_sign(title: str) -> int:
    t = title.lower()
    return -1 if any(re.search(p, t) for p in _NEGATIVE) else 1


def with_surprises(
    events: Iterable[EconomicEvent], lookback: timedelta = timedelta(days=5 * 365)
) -> list[EconomicEvent]:
    """Fill ``surprise`` (actual − forecast) and ``z_surprise`` (surprise ÷ s.d. of this indicator's past
    surprises over ``lookback``, sign-normalised). Only EARLIER releases are used for the s.d., so there is
    no lookahead. Needs at least 8 past surprises; otherwise z_surprise stays empty."""
    ordered = sorted(events, key=lambda e: e.time_utc)
    history: dict[tuple[str, str], list[tuple[datetime, float]]] = defaultdict(list)
    out = []
    for e in ordered:
        if e.actual is None or e.forecast is None:
            out.append(e)
            continue
        s = e.actual - e.forecast
        key = (e.source, e.event_id)
        past = [v for t, v in history[key] if e.time_utc - t <= lookback]
        z = None
        if len(past) >= 8:
            mean = sum(past) / len(past)
            sd = math.sqrt(sum((v - mean) ** 2 for v in past) / (len(past) - 1))
            if sd > 0:
                z = surprise_sign(e.title) * s / sd
        history[key].append((e.time_utc, s))
        out.append(e.model_copy(update={"surprise": s, "z_surprise": z}))
    return out


def describe_surprise(e: EconomicEvent) -> str | None:
    """'US CPI 3.4 vs 3.2 expected: hotter than forecast (usually currency-positive)'."""
    if e.actual is None or e.forecast is None:
        return None
    unit = "%" if e.unit == "%" else ""
    if e.actual == e.forecast:
        return f"{e.label} {e.actual:g}{unit}, as expected"
    higher = e.actual > e.forecast
    good = (1 if higher else -1) * surprise_sign(e.title) > 0
    word = "higher" if higher else "lower"
    if "cpi" in e.title.lower() or "inflation" in e.title.lower():
        word = "hotter" if higher else "cooler"
    effect = f"usually {e.currency}-positive" if good else f"usually {e.currency}-negative"
    return f"{e.label} {e.actual:g}{unit} vs {e.forecast:g}{unit} expected: {word} than forecast ({effect})"
