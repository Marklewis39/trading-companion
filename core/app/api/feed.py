"""How fresh the live prices are, measured rather than assumed (``GET /v1/feed``)."""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timedelta
from typing import Any

from app.domain import Quote

FEED_INTERVAL = 0.1  # seconds between reads; MT5 keeps the ticks in between, so none are lost


def tick_data(q: Quote) -> dict[str, str]:
    return {"bid": str(q.bid), "ask": str(q.ask), "ts": q.ts.isoformat()}


class FeedStats:
    def __init__(self) -> None:
        self._last: dict[str, Quote] = {}
        self._times: dict[str, deque[datetime]] = defaultdict(lambda: deque(maxlen=6000))
        self._reads: deque[float] = deque(maxlen=600)  # about the last minute

    def add(self, q: Quote) -> None:
        self._last[q.symbol] = q
        self._times[q.symbol].append(q.ts)

    def read_done(self, seconds: float) -> None:
        self._reads.append(seconds)

    def snapshot(self, now: datetime) -> dict[str, Any]:
        """``age_s`` compares the broker's clock with this PC's, so it can be off by their difference."""
        reads = sorted(self._reads)
        minute = now - timedelta(minutes=1)
        return {
            "interval_ms": round(FEED_INTERVAL * 1000),
            "read_ms": round(reads[len(reads) // 2] * 1000, 1) if reads else None,
            "markets": [{"symbol": s, "last_tick": q.ts.isoformat(), "age_s": round((now - q.ts).total_seconds(), 1),
                         "ticks_last_minute": sum(1 for t in self._times[s] if t > minute)}
                        for s, q in sorted(self._last.items())],
        }  # fmt: skip
