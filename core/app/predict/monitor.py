"""Live reliability of the probabilities (T27): does "55%" still mean 55%?

Per 5-point band: how many ideas, the average stated probability and how often they actually won. When, over at
least 50 closed trades, the realised win rate is more than 2 binomial standard errors from the average stated
probability, the model is demoted to the base rate and an event is raised.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from app.predict.calibration import reliability

MIN_TRADES = 50
MAX_Z = 2.0


@dataclass
class LiveReliability:
    n: int
    stated: float | None  # average stated P(win)
    realised: float | None
    z: float
    demote: bool
    bands: list[dict[str, float]]

    def text(self) -> str:
        if not self.n or self.stated is None or self.realised is None:
            return "Not checked live yet."
        return f"model checked live: {self.realised:.0%} when it said {self.stated:.0%} ({self.n} trades)"

    def to_dict(self) -> dict[str, Any]:
        return {"n": self.n, "stated": self.stated, "realised": self.realised, "z": self.z, "demote": self.demote,
                "bands": self.bands, "text": self.text()}  # fmt: skip


def check(stated: Sequence[float], won: Sequence[bool]) -> LiveReliability:
    p, y = np.asarray(stated, float), np.asarray(won, float)
    n = int(p.size)
    if n == 0:
        return LiveReliability(0, None, None, 0.0, False, [])
    m, r = float(p.mean()), float(y.mean())
    se = math.sqrt(max(m * (1 - m), 1e-9) / n)
    z = (r - m) / se
    return LiveReliability(n, m, r, z, n >= MIN_TRADES and abs(z) > MAX_Z, reliability(p, y))
