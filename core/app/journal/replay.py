"""Replays skipped ideas on the prices that followed (T20), so the weekly review can say what the rules cost and saved.

Simple on purpose: the idea is taken to fill at its planned entry, and news, partial closes and costs other than the
spread are left out. When one bar touches both levels, the stop counts first."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from app.domain import Bar, Side

from .trades import SignalRecord, TradeJournal

log = logging.getLogger(__name__)

HORIZON = timedelta(days=10)  # after this an idea that touched nothing counts as "neither"
SETTLE = timedelta(hours=1)  # younger ideas may still be waiting for the user's approval


def idea_outcome(s: SignalRecord, bars: Sequence[Bar]) -> str | None:
    """ "target" or "stop", whichever came first; None while neither was touched. Bars are bid prices."""
    if s.stop is None or s.target is None:
        return None
    for b in bars:
        if b.ts_open < s.at:
            continue  # part of this bar was before the idea
        if s.side is Side.BUY:
            stopped, won = b.low <= s.stop, b.high >= s.target
        else:  # a sell closes at the ask
            ask = b.spread or Decimal(0)
            stopped, won = b.high + ask >= s.stop, b.low + ask <= s.target
        if stopped:
            return "stop"
        if won:
            return "target"
    return None


async def replay_skipped(
    journal: TradeJournal,
    get_bars: Callable[[str, datetime, datetime], Awaitable[Sequence[Bar]]],
    now: datetime,
) -> int:
    """Fill in ``outcome_if_taken`` for skipped ideas that have been decided. Returns how many were filled in."""
    done = 0
    for s in journal.signals(now - 3 * HORIZON, now - SETTLE, taken=False):
        if s.outcome_if_taken is not None or s.stop is None or s.target is None:
            continue
        try:
            bars = await get_bars(s.symbol, s.at, min(now, s.at + HORIZON))
        except Exception as e:  # one market without prices must not stop the rest
            log.info("cannot replay the skipped idea on %s: %s", s.symbol, e)
            continue
        result = idea_outcome(s, bars)
        if result is None and bars and now >= s.at + HORIZON:
            result = "neither"
        if result is not None:
            journal.record_signal(s.model_copy(update={"outcome_if_taken": result}))
            done += 1
    return done
