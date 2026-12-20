"""Validation status of each strategy. Only the validation lab (T14) may mark one ``approved``; until then its
signals can only be paper-traded. Kept tiny (no heavy imports) because the execution engine reads it."""

from __future__ import annotations

import json
from collections.abc import Iterable
from enum import StrEnum
from pathlib import Path

from app.domain.symbols import canonical_symbol


class Status(StrEnum):
    DRAFT = "draft"  # a user plan still being written
    PAPER = "paper"  # default: may only paper-trade
    APPROVED = "approved"  # passed T14: may trade the live account (within the user's autonomy settings)
    RETIRED = "retired"  # switched off after failing
    CONTROL = "control"  # kept only as a comparison (e.g. pre-FOMC drift); never trades live


class StatusStore:
    def __init__(self, path: Path | None = None, managed: Iterable[str] = ()) -> None:
        self.path = path
        self.managed = set(managed)  # strategy ids this store governs (the built-in library); "user:*" always
        self._s: dict[str, Status] = {}
        self._markets: dict[str, list[str]] = {}  # approved strategy -> the markets it was approved on
        if path is not None and path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if "status" in raw and isinstance(raw["status"], dict):
                self._markets = {k: list(v) for k, v in raw.get("markets", {}).items()}
                raw = raw["status"]
            self._s = {k: Status(v) for k, v in raw.items()}

    def get(self, strategy_id: str, default: Status = Status.PAPER) -> Status:
        return self._s.get(strategy_id, default)

    def set(self, strategy_id: str, status: Status, *, by: str, markets: Iterable[str] | None = None) -> None:
        """``by`` must be "validation_lab" to approve: nothing else can promote a strategy to live.
        ``markets``: canonical symbols the approval covers (None = any market)."""
        if status is Status.APPROVED and by != "validation_lab":
            raise PermissionError("only the validation lab (T14) can approve a strategy for live trading")
        self._s[strategy_id] = status
        if status is Status.APPROVED and markets is not None:
            self._markets[strategy_id] = sorted({canonical_symbol(m) for m in markets})
        else:
            self._markets.pop(strategy_id, None)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            body = {"status": {k: v.value for k, v in self._s.items()}, "markets": self._markets}
            self.path.write_text(json.dumps(body, indent=2), encoding="utf-8")

    def governs(self, strategy_id: str | None) -> bool:
        return strategy_id is not None and (strategy_id in self.managed or strategy_id.startswith("user:"))

    def markets(self, strategy_id: str) -> list[str] | None:
        return self._markets.get(strategy_id)

    def live_allowed(self, strategy_id: str, symbol: str | None = None) -> bool:
        if self.get(strategy_id) is not Status.APPROVED:
            return False
        allowed = self._markets.get(strategy_id)
        return allowed is None or symbol is None or canonical_symbol(symbol) in allowed
