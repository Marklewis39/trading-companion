"""Weekly coach report (T30), in plain language: win rate vs breakeven, average R, rule breaks, top reasons ideas were
rejected, where the user plans better, behaviour flags and **one** focus for next week."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from app.coach.behaviour import flags as behaviour_flags
from app.coach.content import lesson
from app.journal.analytics import MIN_GROUP, by, reject_reasons, stats
from app.journal.trades import SignalRecord, TradeRecord

FOCUS_ORDER = (
    "stop_moved",
    "revenge",
    "lost_more_than_planned",
    "overtrading",
    "holding_losers",
    "closed_early",
)
FOCUS_TEXT = {
    "stop_moved": "Next week, leave every stop exactly where you planned it.",
    "revenge": "Next week, after any loss wait at least an hour and keep the same size.",
    "lost_more_than_planned": "Next week, close or skip trades before high-impact news.",
    "overtrading": "Next week, take only the setups you can explain in one sentence, and at most your daily limit.",
    "holding_losers": "Next week, let the stop close losing trades; do not close winners early to feel better.",
    "closed_early": "Next week, let winners run to the planned target unless the plan's own exit says otherwise.",
}


def coach_report(trades: Sequence[TradeRecord], signals: Sequence[SignalRecord] = (), *, now: datetime,
                 daily_limit: int | None = None, days: int = 7) -> dict[str, Any]:  # fmt: skip
    start = now - timedelta(days=days)
    week = [t for t in trades if t.closed_at >= start]
    sig = [s for s in signals if s.at >= start]
    lines: list[str] = []
    out: dict[str, Any] = {"from": start.isoformat(), "to": now.isoformat(), "trades": len(week)}
    if not week:
        lines.append("No trades closed this week. Paper trades count too: practise a plan or two.")
    else:
        s = stats(week)
        out |= {
            "win_rate": s.win_rate,
            "average_r": float(s.expectancy_r) if s.expectancy_r is not None else None,
        }
        be = None
        if s.avg_win_r and s.avg_loss_r and s.avg_loss_r < 0:
            be = float(-s.avg_loss_r / (s.avg_win_r - s.avg_loss_r))
        out["breakeven"] = be
        vs = (
            f"; you need about {be:.0%} to break even with your average win and loss sizes"
            if be is not None
            else ""
        )
        n_text = "1 trade" if s.n == 1 else f"{s.n} trades"
        won = "1 won" if s.wins == 1 else f"{s.wins} won"
        lines.append(f"{n_text} closed: {won} ({s.win_rate:.0%}){vs}.")
        if s.expectancy_r is not None:
            lines.append(f"Average result {s.expectancy_r:+.2f}R per trade, net {s.net:+.2f}.")
        better = []
        for group, label in (("session", "in the {} session"), ("symbol", "on {}"), ("weekday", "on {}s")):
            gs = [g for g in by(week, group) if g.n >= MIN_GROUP and g.expectancy_r is not None]
            if len(gs) >= 2 and gs[0].expectancy_r is not None and gs[0].expectancy_r > 0:
                better.append(
                    label.format(gs[0].key) + f" ({gs[0].expectancy_r:+.2f}R over {gs[0].n} trades)"
                )
        if better:
            out["better_at"] = better
            lines.append("You plan better " + "; ".join(better) + ".")
    fl = behaviour_flags(week, daily_limit=daily_limit)
    out["flags"] = [f.to_dict() for f in fl]
    out["rule_breaks"] = sum(len(f.trades) for f in fl if f.kind in ("stop_moved", "lost_more_than_planned"))
    lines += [f.text for f in fl]
    reasons = reject_reasons(sig, top=3)
    out["rejected"] = [{"reason": r, "count": n} for r, n in reasons]
    if reasons:
        lines.append(
            "Top reasons ideas were turned down: " + "; ".join(f"{r} ({n})" for r, n in reasons) + "."
        )
    kinds = {f.kind for f in fl}
    focus_kind = next((k for k in FOCUS_ORDER if k in kinds), None)
    if focus_kind:
        focus = FOCUS_TEXT[focus_kind]
        fl0 = next(f for f in fl if f.kind == focus_kind)
        out["lesson"] = fl0.lesson
    elif week and len(week) < 20:
        focus = "Next week, keep following the plan exactly. Under 20 trades, results are mostly luck."
        out["lesson"] = "reading-the-odds"
    else:
        focus = "Next week, write one sentence before each trade saying why you take it."
        out["lesson"] = None
    out["focus"] = focus
    ls = lesson(out["lesson"]) if out.get("lesson") else None
    out["lesson_title"] = ls.title if ls else None
    lines.append(focus)
    out["text"] = "\n".join(lines)
    return out
