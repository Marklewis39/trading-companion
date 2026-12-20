"""News and events (T08). Part A: economic calendar and event-risk protection."""

from .calendar import Calendar, CalendarStore
from .events import (
    EconomicEvent,
    Impact,
    Tier,
    classify_tier,
    describe_surprise,
    surprise_sign,
    with_surprises,
)
from .mapping import InstrumentMap
from .risk import BlockDecision, EventRiskFilter, WindowSettings, window_for
from .sources import CalendarSource, CsvCalendar, FinnhubCalendar, Mt5CalendarFile

__all__ = [
    "BlockDecision",
    "Calendar",
    "CalendarSource",
    "CalendarStore",
    "CsvCalendar",
    "EconomicEvent",
    "EventRiskFilter",
    "FinnhubCalendar",
    "Impact",
    "InstrumentMap",
    "Mt5CalendarFile",
    "Tier",
    "WindowSettings",
    "classify_tier",
    "describe_surprise",
    "surprise_sign",
    "window_for",
    "with_surprises",
]
