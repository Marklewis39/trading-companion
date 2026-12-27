"""Find MetaTrader 5 terminals installed on this PC (for the account picker in onboarding, T23)."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Terminal:
    exe: Path
    data_dir: Path | None  # %APPDATA%/MetaQuotes/Terminal/<id>: MQL5 folder, logs, overlay files (T29)

    @property
    def name(self) -> str:
        return self.exe.parent.name


def terminal_running() -> bool:
    """Is any MetaTrader 5 open? Asked before connecting, because connecting would start a closed one."""
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq terminal64.exe", "/NH", "/FO", "CSV"], capture_output=True,
                         timeout=20, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # fmt: skip
    return b"terminal64.exe" in out.stdout.lower()


def _roots() -> list[Path]:
    roots = []
    for var in ("ProgramFiles", "ProgramFiles(x86)", "APPDATA", "LOCALAPPDATA"):
        value = os.environ.get(var)
        if value:
            roots.append(Path(value))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "Programs")
    return roots


def _read_origin(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-16", "utf-8"):
        try:
            return raw.decode(enc).strip().lstrip("﻿")
        except UnicodeDecodeError:
            continue
    return ""


def data_dirs(appdata: Path | None = None) -> dict[Path, Path]:
    """Map install folder → data folder using each data folder's ``origin.txt``."""
    base = appdata or Path(os.environ.get("APPDATA", "")) / "MetaQuotes" / "Terminal"
    found: dict[Path, Path] = {}
    if not base.is_dir():
        return found
    for d in base.iterdir():
        origin = d / "origin.txt"
        if origin.is_file():
            text = _read_origin(origin)
            if text:
                found[Path(text).resolve()] = d
    return found


def find_terminals(roots: list[Path] | None = None) -> list[Terminal]:
    dirs = data_dirs()
    seen: set[Path] = set()
    out: list[Terminal] = []
    for root in roots or _roots():
        if not root.is_dir():
            continue
        try:
            candidates = list(root.glob("*/terminal64.exe"))
        except OSError:
            continue
        for exe in candidates:
            exe = exe.resolve()
            if exe in seen:
                continue
            seen.add(exe)
            data = dirs.get(exe.parent)
            if data is None and (exe.parent / "MQL5").is_dir():
                data = exe.parent  # portable install keeps data next to the exe
            out.append(Terminal(exe=exe, data_dir=data))
    return sorted(out, key=lambda t: t.name.lower())
