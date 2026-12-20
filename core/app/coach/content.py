"""Learn-mode content (T30): the glossary and the lessons path, read from ``core/content/``.

- ``content/glossary.yaml``: one plain sentence per term, plus the lesson that explains it in depth.
- ``content/lessons/NN-*.md``: a YAML front matter (id, order, title, minutes, the mistakes it addresses, a one-line
  takeaway, a tiny quiz) and a short Markdown body.

No content may promise profit: :func:`banned_phrases` finds "guaranteed", "risk-free", "can't lose" and friends
(tests run it over every content file and the panel's text).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import yaml

CONTENT_DIR = Path(__file__).resolve().parents[2] / "content"

BANNED = (
    r"guarantee(?:d|s)?",
    r"risk[- ]free",
    r"can[’']?t lose",
    r"cannot lose",
    r"sure[- ]fire",
    r"no[- ]lose",
    r"100% (?:win|safe|profit)",
)
_BANNED_RE = re.compile(r"\b(?:" + "|".join(BANNED) + r")\b", re.IGNORECASE)
_NEGATION = re.compile(r"\b(?:not|no|never|nothing is|isn't|aren't|without)\b[^.!?]{0,25}$", re.IGNORECASE)


def banned_phrases(text: str) -> list[str]:
    """Profit promises in ``text``. Negated uses ("not guarantees", "nothing is guaranteed") are allowed."""
    out = []
    for m in _BANNED_RE.finditer(text):
        if _NEGATION.search(text[max(0, m.start() - 40) : m.start()]):
            continue
        out.append(m.group(0))
    return out


@dataclass(frozen=True)
class Term:
    key: str
    term: str
    short: str
    lesson: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "term": self.term, "short": self.short, "lesson": self.lesson}


@dataclass(frozen=True)
class Question:
    q: str
    options: list[str]
    answer: int
    why: str


@dataclass(frozen=True)
class Lesson:
    id: str
    order: int
    title: str
    minutes: int
    body: str
    takeaway: str
    mistakes: list[str] = field(default_factory=list)
    quiz: list[Question] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {"id": self.id, "order": self.order, "title": self.title, "minutes": self.minutes,
                "takeaway": self.takeaway}  # fmt: skip

    def public(self) -> dict[str, Any]:
        """For the panel: the quiz without the answers."""
        return self.summary() | {"body": self.body,
                                 "quiz": [{"q": q.q, "options": q.options} for q in self.quiz]}  # fmt: skip


@cache
def glossary(path: Path | None = None) -> dict[str, Term]:
    raw = yaml.safe_load((path or CONTENT_DIR / "glossary.yaml").read_text(encoding="utf-8")) or {}
    return {
        k: Term(key=k, term=str(v["term"]), short=str(v["short"]), lesson=v.get("lesson"))
        for k, v in raw.items()
    }


def parse_lesson(text: str) -> Lesson:
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n(.*)$", text, re.DOTALL)
    if not m:
        raise ValueError("lesson needs a YAML front matter between --- lines")
    meta = yaml.safe_load(m.group(1)) or {}
    quiz = [Question(q=str(x["q"]), options=[str(o) for o in x["options"]], answer=int(x["answer"]),
                     why=str(x.get("why", ""))) for x in meta.get("quiz") or []]  # fmt: skip
    for q in quiz:
        if not 0 <= q.answer < len(q.options):
            raise ValueError(f"quiz answer out of range in {meta.get('id')}: {q.q}")
    return Lesson(id=str(meta["id"]), order=int(meta["order"]), title=str(meta["title"]),
                  minutes=int(meta.get("minutes", 4)), body=m.group(2).strip(), takeaway=str(meta.get("takeaway", "")),
                  mistakes=[str(x) for x in meta.get("mistakes") or []], quiz=quiz)  # fmt: skip


@cache
def lessons(folder: Path | None = None) -> tuple[Lesson, ...]:
    d = folder or CONTENT_DIR / "lessons"
    out = [parse_lesson(p.read_text(encoding="utf-8")) for p in sorted(d.glob("*.md"))]
    return tuple(sorted(out, key=lambda x: x.order))


def lesson(lesson_id: str) -> Lesson | None:
    return next((x for x in lessons() if x.id == lesson_id), None)


def lesson_for(mistake: str) -> Lesson | None:
    """The first lesson (in path order) that addresses a mistake or behaviour flag."""
    return next((x for x in lessons() if mistake in x.mistakes), None)
