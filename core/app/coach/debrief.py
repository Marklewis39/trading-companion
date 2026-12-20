"""Trade debrief (T30): one card per closed trade, paper or real, made the moment the journal records it.

Plan vs reality (the odds the plan stated next to the outcome), the result in R, whether the stop was respected,
what the market did (best and worst excursion in R, as a small level snapshot) and **one** lesson. Never a lecture:
the lesson is the single most important one for this trade.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import Field

from app.coach.behaviour import REVENGE_SIZE_UP, REVENGE_WINDOW
from app.coach.content import lesson
from app.domain import Side
from app.domain.base import DomainModel
from app.journal.analytics import STOP_DISCIPLINE_R
from app.journal.trades import TradeRecord


class Debrief(DomainModel):
    position_id: str
    symbol: str
    side: Side
    venue: str
    opened_at: datetime
    closed_at: datetime
    made_at: datetime
    net: Decimal
    r: float | None
    outcome: str  # "target" | "stop" | "closed" (by hand, time or strategy exit)
    headline: str
    plan_vs_reality: str
    stop: str
    market: str
    snapshot: dict[str, float | None] = Field(default_factory=dict)
    lesson_id: str
    lesson_title: str
    lesson_text: str
    flags: list[str] = Field(default_factory=list)


def _f(x: Decimal | None) -> float | None:
    return float(x) if x is not None else None


def _outcome(t: TradeRecord) -> str:
    tol = abs(t.entry - t.planned_stop) * Decimal("0.1") if t.planned_stop is not None else Decimal(0)
    if t.planned_target is not None and abs(t.exit - t.planned_target) <= max(tol, Decimal("1e-9")):
        return "target"
    if t.planned_stop is not None and abs(t.exit - t.planned_stop) <= max(tol, Decimal("1e-9")):
        return "stop"
    beyond = t.planned_stop is not None and ((t.side is Side.BUY and t.exit < t.planned_stop)
                                             or (t.side is Side.SELL and t.exit > t.planned_stop))  # fmt: skip
    return "stop" if beyond else "closed"


def make_debrief(
    t: TradeRecord, recent: Sequence[TradeRecord] = (), *, now: datetime | None = None
) -> Debrief:
    """``recent``: trades closed before this one (for the revenge check)."""
    r = t.realised_r
    rf = float(r) if r is not None else None
    outcome = _outcome(t)
    won = t.net > 0
    flags: list[str] = []
    stop_dist = abs(t.entry - t.planned_stop) if t.planned_stop is not None else None

    # --- plan vs reality
    p = t.predicted_p_target if t.predicted_p_target is not None else t.predicted_p_win
    what = "reach the target first" if t.predicted_p_target is not None else "make money after costs"
    if p is None:
        pvr = "No odds were recorded for this trade (opened outside the planner)."
    else:
        happened = {"target": "the target was reached", "stop": "the stop was hit"}.get(
            outcome, f"it was closed {'in profit' if won else 'at a loss'} before either level"
        )
        surprise = (won and p < 0.35) or (not won and p > 0.65)
        pvr = (f"The plan gave it a {p:.0%} chance to {what}; {happened}. "
               + ("A surprise either way says little: odds are about many trades, not one."
                  if surprise else "One trade cannot confirm or disprove the odds."))  # fmt: skip
        if surprise:
            flags.append("odds_surprise")

    # --- the stop
    if t.planned_stop is None:
        stop_txt = "No stop was set: one bad move could have cost far more than planned."
        flags.append("no_stop")
    elif t.tags.get("stop_moved") == "wider":
        stop_txt = "The stop was moved further away during the trade, so the loss could grow beyond the plan."
        flags.append("stop_moved")
    elif r is not None and r < STOP_DISCIPLINE_R:
        stop_txt = (f"It lost {abs(rf or 0):.2f}R, more than the 1R planned: the stop filled worse than its price "
                    "(a gap or slippage, often around news) or was not honoured.")  # fmt: skip
        flags.append("lost_more_than_planned")
    else:
        stop_txt = "The stop was respected: the loss stayed within the plan." if not won else \
            "The stop stayed in place the whole time."  # fmt: skip

    # --- what the market did
    mfe_r = float(t.mfe / stop_dist) if t.mfe is not None and stop_dist else None
    mae_r = float(t.mae / stop_dist) if t.mae is not None and stop_dist else None
    hours = t.hold.total_seconds() / 3600
    held = f"{hours:.1f} hours" if hours < 48 else f"{hours / 24:.1f} days"
    if mfe_r is not None and mae_r is not None:
        market = (f"Over {held}, price went at best {mfe_r:.1f}R in the trade's favour and at worst {mae_r:.1f}R "
                  "against it.")  # fmt: skip
        if not won and mfe_r >= 1:
            market += (
                " It was clearly in profit before turning: a partial exit or trailing stop rule could help."
            )
    else:
        market = f"The trade was open for {held}."
    if (
        won
        and r is not None
        and t.planned_r is not None
        and Decimal(0) < r < Decimal("0.5")
        and t.planned_r >= 2
    ):
        flags.append("closed_early")

    # --- revenge
    prev = [
        x
        for x in recent
        if x.net < 0 and x.closed_at <= t.opened_at and t.opened_at - x.closed_at <= REVENGE_WINDOW
    ]
    if prev:
        last = max(prev, key=lambda x: x.closed_at)
        bigger = t.lots > last.lots * REVENGE_SIZE_UP or (
            t.planned_risk is not None
            and last.planned_risk is not None
            and t.planned_risk > last.planned_risk * REVENGE_SIZE_UP
        )
        if bigger:
            flags.append("revenge")

    # --- one lesson, most important first
    pick = next((f for f in ("no_stop", "stop_moved", "revenge", "lost_more_than_planned", "closed_early",
                             "odds_surprise") if f in flags), "")  # fmt: skip
    lesson_id = {"no_stop": "stops-and-targets", "stop_moved": "psychology", "revenge": "risk-per-trade",
                 "lost_more_than_planned": "news-and-volatility", "closed_early": "stops-and-targets",
                 "odds_surprise": "reading-the-odds"}.get(pick, "reading-the-odds" if p is not None else "stops-and-targets")  # fmt: skip
    why = {
        "no_stop": "Always set the stop before you enter.",
        "stop_moved": "Leave the stop where you planned it; moving it away turns a small loss into a big one.",
        "revenge": "This trade came soon after a loss with a bigger size. Keep the same small risk after a loss.",
        "lost_more_than_planned": "Big news can make price jump past a stop; avoid holding trades into it.",
        "closed_early": "Closing winners far below the plan means you need many more winners to pay for each loss.",
        "odds_surprise": "Judge odds over dozens of trades, not one.",
    }.get(pick)
    ls = lesson(lesson_id)
    lesson_text = why or (ls.takeaway if ls else "")
    rtxt = f"{rf:+.2f}R" if rf is not None else "no planned risk recorded"
    head = {"target": "Target reached", "stop": "Stopped out"}.get(outcome, "Closed")
    headline = f"{head}: {t.side.value.upper()} {t.symbol}, {t.net:+.2f} ({rtxt})."
    return Debrief(position_id=t.position_id, symbol=t.symbol, side=t.side, venue=t.tags.get("venue", "live"),
                   opened_at=t.opened_at, closed_at=t.closed_at, made_at=now or t.closed_at, net=t.net, r=rf,
                   outcome=outcome, headline=headline, plan_vs_reality=pvr, stop=stop_txt, market=market,
                   snapshot={"entry": _f(t.entry), "stop": _f(t.planned_stop), "target": _f(t.planned_target),
                             "exit": _f(t.exit), "best_r": mfe_r, "worst_r": mae_r},
                   lesson_id=lesson_id, lesson_title=ls.title if ls else "", lesson_text=lesson_text,
                   flags=flags)  # fmt: skip


def debrief_dict(d: Debrief) -> dict[str, Any]:
    return d.model_dump(mode="json")
