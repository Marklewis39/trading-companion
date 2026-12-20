"""Crash reports (T25). Written to a local file only: nothing is ever sent. If the user wants help, they choose to
attach the file themselves. Keys, account numbers, e-mail addresses and the Windows user name are removed first."""

from __future__ import annotations

import platform
import re
import sys
import traceback
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType

from app.version import VERSION

KEEP = 20
_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)([a-z]:[\\/]+users[\\/]+|/home/|/Users/)[^\\/\s\"']+"), r"\1<user>"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<email>"),
    (re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key|authorization|bearer)\b(\W{1,4})[^\s,;)}]+"), r"\1\2<removed>"),
    (re.compile(r"\b(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{20,}\b"), "<removed>"),
    (re.compile(r"\d{5,}"), "<number>"),
)  # fmt: skip


def scrub(text: str) -> str:
    for pattern, put in _RULES:
        text = pattern.sub(put, text)
    return text


def write(folder: Path, kind: type[BaseException], error: BaseException, tb: TracebackType | None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    body = scrub("".join(traceback.format_exception(kind, error, tb)))
    path = folder / f"crash-{now:%Y%m%d-%H%M%S-%f}.txt"
    path.write_text(f"Trading Companion {VERSION}\n{platform.platform()}\n{now.isoformat(timespec='seconds')}\n\n{body}",
                    encoding="utf-8")  # fmt: skip
    for old in sorted(folder.glob("crash-*.txt"))[:-KEEP]:
        old.unlink(missing_ok=True)
    return path


def install(folder: Path) -> None:
    def hook(kind: type[BaseException], error: BaseException, tb: TracebackType | None) -> None:
        if not issubclass(kind, KeyboardInterrupt):
            path = write(folder, kind, error, tb)
            sys.stderr.write(f"The trading core stopped because of an error. Details: {path}\n")
        sys.__excepthook__(kind, error, tb)

    sys.excepthook = hook
