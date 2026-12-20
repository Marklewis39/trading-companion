"""Probability-aware sizing hook for the risk manager (T27 -> T16).

Kelly on the cautious end of the probability: ``kelly = p_low - (1 - p_low) / R_net``. Risk per trade moves
between half and one and a half times the base risk, in proportion to ``kelly / kelly_ref``, and never above the
hard caps. Only in Stage B (the strategy is approved by the validation lab and has finished paper trading);
Stage A always uses the fixed base risk.
"""

from __future__ import annotations

from app.domain.signals import ProbEstimate

KELLY_REF = 0.10  # a 10% full-Kelly edge earns exactly the base risk


def kelly(p_low: float, r_net: float) -> float:
    if r_net <= 0:
        return -1.0
    return p_low - (1 - p_low) / r_net


def risk_fraction(base: float, p: ProbEstimate | None, r_net: float, *, stage_b: bool, cap: float,
                  kelly_ref: float = KELLY_REF) -> float:  # fmt: skip
    """Risk per trade (share of equity) for one idea."""
    if not stage_b or p is None:
        return min(base, cap)
    k = kelly(p.low, r_net)
    scale = min(max(k / kelly_ref, 0.5), 1.5)
    return min(base * scale, cap)
