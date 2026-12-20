"""Writes the files the MT5 ``CompanionOverlay`` indicator draws from (T29).

One file per account and chart symbol: ``<Common\\Files>\\companion\\<login>_<broker symbol>.json``. Using the
broker's own symbol name (e.g. ``XAUUSD.m``) means the indicator needs no mapping for suffixes, and the login in
the name keeps several terminals on one PC apart (they share the Common folder).

Writes are atomic (temp file, then rename) and at most once per second per symbol; a newer plan that arrives inside
that second is kept and written by ``flush()``.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.news.events import EconomicEvent
from app.news.sources import common_files_dir
from app.planner.planner import TradePlan

MIN_INTERVAL = 1.0
_SAFE = re.compile(r"[^A-Za-z0-9._#+-]")


def overlay_dir() -> Path:
    return common_files_dir() / "companion"


def file_name(login: str, symbol: str) -> str:
    return f"{_SAFE.sub('_', login)}_{_SAFE.sub('_', symbol)}.json"


def payload(symbol: str, plan: TradePlan | None, *, currency: str, now: datetime,
            next_event: EconomicEvent | None = None, zones: Sequence[dict[str, Any]] = ()) -> dict[str, Any]:  # fmt: skip
    body: dict[str, Any] = {"v": 1, "symbol": symbol, "updated_utc": now.astimezone(UTC).isoformat(timespec="seconds"),
                            "plan": None, "zones": list(zones), "next_event": None}  # fmt: skip
    if plan is not None and plan.side is not None:
        body["plan"] = {
            "side": plan.side.value,
            "entry": float(plan.entry),
            "stop": float(plan.stop),
            "target": float(plan.target),
            "lots": float(plan.lots),
            "risk_money": float(plan.risk_money),
            "reward_money": float(plan.reward_money),
            "currency": currency,
            "verdict": plan.verdict.value,
            "p_target": round(plan.sim.p_target, 3) if plan.sim else None,
            "expires_utc": plan.expires_at.astimezone(UTC).isoformat(timespec="seconds"),
        }
    if next_event is not None:
        body["next_event"] = {"time_utc": next_event.time_utc.astimezone(UTC).isoformat(timespec="seconds"),
                              "title": next_event.title, "currency": next_event.currency}  # fmt: skip
    return body


@dataclass
class OverlayWriter:
    login: str
    folder: Path = field(default_factory=overlay_dir)
    clock: Callable[[], float] = time.monotonic
    _last: dict[str, float] = field(default_factory=dict)
    _pending: dict[str, dict[str, Any]] = field(default_factory=dict)

    def path(self, symbol: str) -> Path:
        return self.folder / file_name(self.login, symbol)

    def write(self, body: dict[str, Any]) -> bool:
        """Write now, or keep it for ``flush()`` if this symbol was written less than a second ago."""
        symbol = str(body["symbol"])
        if self.clock() - self._last.get(symbol, -1e9) < MIN_INTERVAL:
            self._pending[symbol] = body
            return False
        self._write(symbol, body)
        return True

    def flush(self) -> int:
        n = 0
        for symbol in list(self._pending):
            if self.clock() - self._last.get(symbol, -1e9) >= MIN_INTERVAL:
                self._write(symbol, self._pending.pop(symbol))
                n += 1
        return n

    def clear(self, symbol: str) -> None:
        """Remove the bot's drawing from that chart (the indicator deletes its objects when the file is gone)."""
        self._pending.pop(symbol, None)
        self.path(symbol).unlink(missing_ok=True)

    def _write(self, symbol: str, body: dict[str, Any]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        target = self.path(symbol)
        tmp = target.with_suffix(".tmp")
        # MQL5 reads it with FILE_ANSI + CP_UTF8: plain UTF-8, no BOM, one line
        tmp.write_text(json.dumps(body, separators=(",", ":"), ensure_ascii=True), encoding="utf-8")
        os.replace(tmp, target)
        self._last[symbol] = self.clock()
