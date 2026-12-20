"""Saved traders: one JSON file each (history and latest card) in ``copy/`` of the data folder."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from app.copytrade.importers import fingerprint
from app.copytrade.models import TraderHistory

_ID = re.compile(r"[0-9a-f]{12}")


class TraderStore:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def _path(self, trader_id: str) -> Path | None:
        return self.folder / f"{trader_id}.json" if _ID.fullmatch(trader_id) else None

    def save(self, name: str, h: TraderHistory, card: dict[str, Any]) -> dict[str, Any]:
        doc = {"id": fingerprint(h), "name": name, **card}
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / f"{doc['id']}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"card": doc, "history": h.model_dump(mode="json")}), encoding="utf-8")
        os.replace(tmp, path)
        return doc

    def card(self, trader_id: str) -> dict[str, Any] | None:
        path = self._path(trader_id)
        if path is None or not path.exists():
            return None
        doc: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))["card"]
        return doc

    def history(self, trader_id: str) -> TraderHistory | None:
        path = self._path(trader_id)
        if path is None or not path.exists():
            return None
        return TraderHistory.model_validate(json.loads(path.read_text(encoding="utf-8"))["history"])

    def cards(self) -> list[dict[str, Any]]:
        """Newest first; a damaged file is skipped, not fatal."""
        out = []
        for p in self.folder.glob("*.json") if self.folder.exists() else ():
            try:
                out.append(json.loads(p.read_text(encoding="utf-8"))["card"])
            except (ValueError, KeyError, OSError):
                continue
        return sorted(out, key=lambda c: str(c.get("analysed_at")), reverse=True)

    def remove(self, trader_id: str) -> bool:
        path = self._path(trader_id)
        if path is None or not path.exists():
            return False
        path.unlink()
        return True


def brief(card: dict[str, Any]) -> dict[str, Any]:
    """The line shown in the list of traders."""
    m = card["metrics"]
    return {k: card[k] for k in ("id", "name", "verdict", "score", "source", "currency", "analysed_at")} | {
        "reason": card["reasons"][0] if card["reasons"] else "",
        "months": m["months"], "trades": m["trades"], "total_return": m["total_return"], "max_drawdown": m["max_drawdown"],
    }  # fmt: skip
