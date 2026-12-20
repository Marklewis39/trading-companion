"""Which build this is. The packaged app carries ``build.json`` (version and code hash, written by
``scripts/build.ps1``), because its source files are compiled into the program and cannot be hashed at run time."""

from __future__ import annotations

import json
import sys
from functools import cache
from pathlib import Path
from typing import Any

VERSION = "0.1.0"  # keep equal to desktop/src-tauri/tauri.conf.json and pyproject.toml (a test checks it)


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


@cache
def build_info() -> dict[str, Any]:
    """``{"version": …, "code": …}`` of a packaged build; only the version when run from source."""
    folder = getattr(sys, "_MEIPASS", None)
    if folder is not None:
        path = Path(folder) / "build.json"
        if path.exists():
            info: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
            return info
    return {"version": VERSION}
