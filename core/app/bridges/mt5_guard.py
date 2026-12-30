"""Tells the MT5 ``TradeGuard`` robot when each of the bot's open trades must be closed at the latest.

Some strategies close by the clock (at the end of the trading day). If the app is down at that moment, the trade would
stay open. So the app writes ``<Common\\Files>\\companion\\guard_<login>.txt`` while it runs, and the robot closes what
is still open two minutes after its time. The file outlives the app: that is the point of it.

Only trades of strategies that are still switched on are listed, as the app itself closes no others. Exits that depend
on prices cannot be handed over; those trades keep their stop at the broker.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from app.bridges.overlay import overlay_dir
from app.domain.symbols import canonical_symbol
from app.execution import OrderState
from app.strategies import REGISTRY

if TYPE_CHECKING:
    from app.autopilot import Autopilot

log = logging.getLogger(__name__)


@dataclass
class TradeGuard:
    autopilot: Autopilot
    login: str
    folder: Path = field(default_factory=overlay_dir)
    _sent: str = ""

    def text(self) -> str:
        """``position|symbol|close by (epoch seconds)`` per trade. The robot ignores a file without its last line."""
        on = {(j.strategy, canonical_symbol(j.symbol), j.timeframe) for j in self.autopilot.jobs}
        rows = []
        for o in self.autopilot.plans.engine.orders.values():
            if o.paper or o.state is not OrderState.FILLED or not o.position_id or o.strategy_id is None:
                continue
            if (o.strategy_id, canonical_symbol(o.intent.symbol), o.timeframe) not in on:
                continue
            by = REGISTRY[o.strategy_id]().close_by(o.signal_bar_close or o.created_at)
            if by is not None:
                rows.append(f"{o.position_id}|{o.intent.symbol}|{int(by.timestamp())}")
        return "\n".join(["TC-GUARD 1", *sorted(rows), "END", ""])

    def step(self) -> None:
        target = self.folder / f"guard_{self.login}.txt"
        text = self.text()
        if text == self._sent and target.exists():
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, target)
        self._sent = text

    async def run(self, interval: float = 2.0) -> None:
        while True:
            try:
                self.step()
            except OSError as e:  # MT5 is reading the file at this moment: next time
                log.info("trade guard: %s", type(e).__name__)
            await asyncio.sleep(interval)
