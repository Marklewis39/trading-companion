"""Look-ahead check (T13): replay a strategy on growing prefixes of the data. A strategy that only uses the past
makes exactly the same signals on bars 0..T whether or not bars after T exist. Any difference means it peeked.

The cuts are placed where the strategy fires (a leak only shows on bars where something happens), plus fixed
points. T14 runs this before any strategy can be validated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from app.domain import Timeframe
from app.lab.backtest.engine import Market, features_for
from app.strategies import Strategy, run


@dataclass
class ReplayReport:
    ok: bool
    cuts: list[int] = field(default_factory=list)
    first_mismatch: dict[str, Any] | None = None

    @property
    def text(self) -> str:
        if self.ok:
            return f"No look-ahead found ({len(self.cuts)} replay points)."
        m = self.first_mismatch or {}
        return f"Look-ahead: signals up to bar {m.get('cut')} change when later bars exist. Do not trust results."


def replay_check(strategy: Strategy, market: Market, tf: Timeframe, cuts: int = 4) -> ReplayReport:
    df = market.df
    n = len(df)
    full = run(strategy, features_for(market, tf), gate_regime=False).signals
    at = sorted({s.at for s in full})
    picks = [at[int(i * (len(at) - 1) / max(cuts - 1, 1))] for i in range(cuts)] if at else []
    points = sorted({p for p in [*picks, int(n * 0.5), int(n * 0.8)] if strategy.warmup() < p < n - 1})
    for cut in points:
        end = pd.to_datetime(df["ts_open"].iloc[cut], utc=True) + tf.delta  # close of the cut bar
        higher = None
        if market.higher is not None:  # only higher-timeframe bars already closed at the cut
            higher = {
                k: v[pd.to_datetime(v["ts_open"], utc=True) + k.delta <= end]
                for k, v in market.higher.items()
            }
        part_mkt = Market(market.spec, df.iloc[: cut + 1].reset_index(drop=True), market.events, higher)
        part = run(
            strategy, features_for(part_mkt, tf), gate_regime=False
        ).signals  # strategies keep no state
        want = [s.model_dump() for s in full if s.at <= cut]
        got = [s.model_dump() for s in part]
        if got != want:
            diff = next(
                (i for i, (a, b) in enumerate(zip(got, want, strict=False)) if a != b),
                min(len(got), len(want)),
            )
            return ReplayReport(False, points, {"cut": cut, "index": diff, "got": got[diff] if diff < len(got) else None,
                                                "want": want[diff] if diff < len(want) else None})  # fmt: skip
    return ReplayReport(True, points)
