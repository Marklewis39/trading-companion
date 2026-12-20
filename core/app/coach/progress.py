"""Learning progress (T30): lessons done and quiz scores, practice challenges, suggested lessons.

Lessons unlock in order: the first is open, each next one opens when the previous quiz is passed (at least half
right). A lesson the user's own trades point at (a behaviour flag or a debrief) opens early and is marked
"suggested". Challenges are paper-only practice with progress from the journal; no rewards, no gamification of risk.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.coach.behaviour import revenge_trades
from app.coach.content import Lesson, lessons
from app.journal.analytics import STOP_DISCIPLINE_R
from app.journal.trades import TradeRecord

PASS_SHARE = 0.5


@dataclass(frozen=True)
class Challenge:
    id: str
    title: str
    goal: int
    rules: str


CHALLENGES = (
    Challenge("careful-ten", "Ten careful paper trades", 10,
              "Make 10 paper trades in a row risking at most 1% each and keep every stop. A trade that breaks a rule "
              "starts the count again."),
    Challenge("plan-first", "Plan first", 5,
              "Make 5 paper trades from the Trade Planner whose target is at least 1.5 times the stop."),
    Challenge("calm-after-loss", "Calm after a loss", 10,
              "Make 10 paper trades without opening a bigger trade within an hour of a loss."),
)  # fmt: skip


def careful(t: TradeRecord) -> bool:
    risk = t.tags.get("risk_pct")
    r_ok = risk is not None and Decimal(risk) <= Decimal("0.01")
    stop_ok = t.planned_stop is not None and t.tags.get("stop_moved") != "wider" and (
        t.realised_r is None or t.realised_r >= STOP_DISCIPLINE_R)  # fmt: skip
    return r_ok and stop_ok


def challenge_progress(c: Challenge, trades: Sequence[TradeRecord]) -> int:
    paper = sorted((t for t in trades if t.tags.get("venue") == "paper"), key=lambda t: t.closed_at)
    if c.id == "careful-ten":
        n = 0
        for t in paper:
            n = n + 1 if careful(t) else 0
        return min(n, c.goal)
    if c.id == "plan-first":
        return min(sum(1 for t in paper if t.tags.get("origin") == "planner" and t.planned_r is not None
                       and t.planned_r >= Decimal("1.5")), c.goal)  # fmt: skip
    if c.id == "calm-after-loss":
        bad = {t.position_id for t in revenge_trades(paper)}
        n = 0
        for t in paper:
            n = 0 if t.position_id in bad else n + 1
        return min(n, c.goal)
    return 0


class LearnStore:
    """``learn.db`` in the data folder: quiz results, started challenges, suggested lessons."""

    def __init__(self, path: Path | str = ":memory:") -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        with self.db:
            self.db.execute("create table if not exists lessons (id text primary key, score real, passed integer, "
                            "answered_at text)")  # fmt: skip
            self.db.execute("create table if not exists challenges (id text primary key, started_at text)")
            self.db.execute(
                "create table if not exists suggested (id text primary key, reason text, at text)"
            )

    # lessons
    def record_quiz(self, lesson_id: str, score: float, at: datetime) -> bool:
        passed = score >= PASS_SHARE
        with self.db:
            self.db.execute("insert into lessons values (?,?,?,?) on conflict(id) do update set "
                            "score = max(score, excluded.score), passed = max(passed, excluded.passed), "
                            "answered_at = excluded.answered_at", (lesson_id, score, int(passed), at.isoformat()))  # fmt: skip
        return passed

    def passed(self) -> dict[str, float]:
        return {r[0]: r[1] for r in self.db.execute("select id, score from lessons where passed = 1")}

    def suggest(self, lesson_id: str, reason: str, at: datetime) -> None:
        with self.db:
            self.db.execute("insert into suggested values (?,?,?) on conflict(id) do update set reason = excluded.reason, "
                            "at = excluded.at", (lesson_id, reason, at.isoformat()))  # fmt: skip

    def suggested(self) -> dict[str, str]:
        return {r[0]: r[1] for r in self.db.execute("select id, reason from suggested")}

    def path(self) -> list[dict[str, Any]]:
        """Every lesson with locked / open / done, in order."""
        done, sug = self.passed(), self.suggested()
        out, prev_done = [], True
        for ls in lessons():
            is_done = ls.id in done
            unlocked = prev_done or ls.id in sug or is_done
            out.append(ls.summary() | {"done": is_done, "score": done.get(ls.id), "unlocked": unlocked,
                                       "suggested": sug.get(ls.id) if not is_done else None})  # fmt: skip
            prev_done = is_done
        return out

    def unlocked(self, lesson_id: str) -> bool:
        return any(x["id"] == lesson_id and x["unlocked"] for x in self.path())

    # challenges
    def start(self, challenge_id: str, at: datetime) -> None:
        if not any(c.id == challenge_id for c in CHALLENGES):
            raise KeyError(challenge_id)
        with self.db:
            self.db.execute("insert or replace into challenges values (?, ?)", (challenge_id, at.isoformat()))

    def challenges(self, trades: Sequence[TradeRecord]) -> list[dict[str, Any]]:
        started = {
            r[0]: datetime.fromisoformat(r[1])
            for r in self.db.execute("select id, started_at from challenges")
        }
        out = []
        for c in CHALLENGES:
            since = started.get(c.id)
            n = (
                challenge_progress(c, [t for t in trades if since is not None and t.closed_at >= since])
                if since
                else 0
            )
            out.append({"id": c.id, "title": c.title, "rules": c.rules, "goal": c.goal, "started": since is not None,
                        "progress": n, "done": n >= c.goal})  # fmt: skip
        return out


def grade(ls: Lesson, answers: Sequence[int]) -> dict[str, Any]:
    correct = [i < len(answers) and answers[i] == q.answer for i, q in enumerate(ls.quiz)]
    results = [
        {"correct": c, "answer": q.answer, "why": q.why} for c, q in zip(correct, ls.quiz, strict=True)
    ]
    score = sum(correct) / len(correct) if correct else 1.0
    return {"score": score, "passed": score >= PASS_SHARE, "results": results}


def to_json(x: Any) -> str:
    return json.dumps(x, default=str)
