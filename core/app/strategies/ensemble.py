"""Combine signals from several strategies on one symbol into one recommendation (T12).

* Agreement raises confidence, but strategies of the same family (say two trend followers) count once: correlated
  confirmations make a setup look smarter than it is.
* Conflict between confident signals means "no trade".
* The probability of winning shown to the user comes from the T27 prediction layer (``p_win``); it is never set
  here. Until T27 exists it stays empty.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.strategies.base import GRADE_WEIGHT, Signal

CONFLICT_AT = 0.5  # two opposing signals at or above this confidence cancel out


class Recommendation(BaseModel):
    verdict: Literal["trade", "no_trade", "none"]
    side: Literal["buy", "sell"] | None = None
    confidence: float = 0.0
    p_win: float | None = None  # from T27 only
    reason: str = ""
    signals: list[Signal] = Field(default_factory=list)
    against: list[Signal] = Field(default_factory=list)

    @property
    def best(self) -> Signal | None:
        return max(self.signals, key=lambda s: s.confidence, default=None)


def _score(sigs: list[Signal]) -> float:
    """1 - product of (1 - weighted confidence) over the best signal of each family."""
    best: dict[str, float] = {}
    for s in sigs:
        w = s.confidence * GRADE_WEIGHT.get(s.grade, 0.6)
        key = s.family or s.strategy_id
        best[key] = max(best.get(key, 0.0), w)
    miss = 1.0
    for v in best.values():
        miss *= 1 - v
    return 1 - miss


def combine(signals: list[Signal], *, conflict_at: float = CONFLICT_AT) -> Recommendation:
    entries = [s for s in signals if s.kind == "entry"]
    if not entries:
        return Recommendation(verdict="none", reason="No strategy has a setup right now.")
    buys = [s for s in entries if s.side == "buy"]
    sells = [s for s in entries if s.side == "sell"]
    top_b = max((s.confidence for s in buys), default=0.0)
    top_s = max((s.confidence for s in sells), default=0.0)
    if buys and sells and top_b >= conflict_at and top_s >= conflict_at:
        nb = ", ".join(sorted({s.strategy_name for s in buys}))
        ns = ", ".join(sorted({s.strategy_name for s in sells}))
        return Recommendation(verdict="no_trade", confidence=0.0, signals=entries,
                              reason=f"Strategies disagree ({nb} say buy, {ns} say sell): no trade.")  # fmt: skip
    side: Literal["buy", "sell"] = "buy" if _score(buys) >= _score(sells) else "sell"
    with_, against = (buys, sells) if side == "buy" else (sells, buys)
    conf = _score(with_) * (1 - 0.5 * _score(against))
    fams = len({s.family or s.strategy_id for s in with_})
    reason = (f"{len(with_)} strateg{'y' if len(with_) == 1 else 'ies'} ({fams} independent "
              f"famil{'y' if fams == 1 else 'ies'}) {'says' if len(with_) == 1 else 'say'} {side}")  # fmt: skip
    if against:
        reason += f"; {len(against)} weaker signal{'s' if len(against) > 1 else ''} against"
    return Recommendation(verdict="trade", side=side, confidence=round(min(conf, 0.95), 3), signals=with_,
                          against=against, reason=reason + ".")  # fmt: skip
