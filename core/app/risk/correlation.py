"""Correlation between instruments and the combined risk of correlated positions.

Combined risk of positions with risks rᵢ (signed by direction) = √(Σ rᵢ² + 2 Σ ρᵢⱼ rᵢ rⱼ).
A long EURUSD and a long GBPUSD (ρ≈0.8) add up to almost twice the risk; a long and a short partly cancel.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from app.domain import canonical_symbol

# Used until 60 days of the user's own daily data exist. Conservative, typical recent values.
DEFAULT_RHO: dict[frozenset[str], float] = {
    frozenset({"EURUSD", "GBPUSD"}): 0.8,
    frozenset({"EURUSD", "USDCHF"}): -0.85,
    frozenset({"AUDUSD", "NZDUSD"}): 0.85,
    frozenset({"EURUSD", "AUDUSD"}): 0.7,
    frozenset({"GBPUSD", "USDCHF"}): -0.7,
    frozenset({"XAUUSD", "XAGUSD"}): 0.8,
    frozenset({"US500", "NAS100"}): 0.9,
    frozenset({"US500", "US30"}): 0.9,
    frozenset({"NAS100", "US30"}): 0.8,
    frozenset({"GER40", "US500"}): 0.7,
    frozenset({"BTCUSDT", "ETHUSDT"}): 0.85,
    frozenset({"NAS100", "BTCUSDT"}): 0.5,
    frozenset({"USOIL", "UKOIL"}): 0.95,
}


def _key(symbol: str) -> str:
    c = canonical_symbol(symbol.split(":")[0].replace("/", ""))
    return c


def pearson(a: Sequence[float], b: Sequence[float]) -> float | None:
    n = min(len(a), len(b))
    if n < 20:
        return None
    a, b = a[-n:], b[-n:]
    ma, mb = sum(a) / n, sum(b) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=True))
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if va == 0 or vb == 0:
        return None
    return cov / math.sqrt(va * vb)


def daily_returns(closes: Sequence[float]) -> list[float]:
    return [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes)) if closes[i - 1] > 0]


@dataclass
class Correlations:
    """ρ between symbols: measured from the last ``window`` daily returns, else the default table, else 0."""

    window: int = 60
    measured: dict[frozenset[str], float] = field(default_factory=dict)
    defaults: Mapping[frozenset[str], float] = field(default_factory=lambda: DEFAULT_RHO)

    def update(self, daily_closes: Mapping[str, Sequence[float]]) -> None:
        rets = {_key(s): daily_returns(c)[-self.window :] for s, c in daily_closes.items()}
        names = sorted(rets)
        for i, a in enumerate(names):
            for b in names[i + 1 :]:
                r = pearson(rets[a], rets[b])
                if r is not None:
                    self.measured[frozenset({a, b})] = r

    def rho(self, a: str, b: str) -> float:
        ka, kb = _key(a), _key(b)
        if ka == kb:
            return 1.0
        pair = frozenset({ka, kb})
        if pair in self.measured:
            return self.measured[pair]
        return self.defaults.get(pair, 0.0)


@dataclass(frozen=True)
class Exposure:
    symbol: str
    risk: Decimal  # money at risk, >= 0
    direction: int  # +1 long, -1 short


def combined_risk(items: Sequence[Exposure], corr: Correlations) -> Decimal:
    """√(Σ rᵢ² + 2 Σ ρᵢⱼ rᵢ rⱼ) with rᵢ signed by direction. Never below the largest single risk's share."""
    r = [float(e.risk) * e.direction for e in items]
    total = sum(x * x for x in r)
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            total += 2 * corr.rho(items[i].symbol, items[j].symbol) * r[i] * r[j]
    return Decimal(str(math.sqrt(max(total, 0.0))))


def correlated_group(symbol: str, others: Sequence[str], corr: Correlations, threshold: float) -> list[str]:
    """Symbols among ``others`` whose |ρ| with ``symbol`` exceeds ``threshold`` (the group it would join)."""
    return [o for o in others if _key(o) == _key(symbol) or abs(corr.rho(symbol, o)) > threshold]
