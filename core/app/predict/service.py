"""The prediction layer as the rest of the app uses it (T27): datasets, the model store, and the probability
attached to each live idea, with the skip rule and the card text."""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from app.domain import SymbolSpec, Timeframe
from app.domain.signals import ProbEstimate
from app.lab.backtest.engine import Market, features_for
from app.lab.costs import CostSettings
from app.predict.features import FEATURES, row
from app.predict.labels import Event, label
from app.predict.metalabel import MetaModel, MetaSettings, train
from app.predict.monitor import LiveReliability
from app.strategies import Signal, Strategy
from app.strategies.context import Features

Arr = np.ndarray[Any, np.dtype[np.float64]]
MARGIN = 0.03


def dataset(strategy: Strategy, markets: Sequence[tuple[Market, Timeframe]],
            costs: CostSettings | None = None) -> tuple[list[Event], Arr]:  # fmt: skip
    """Every past idea of ``strategy`` on these markets and timeframes, labelled, with its feature row; sorted by
    time (pooled across symbols and timeframes)."""
    pairs: list[tuple[Event, list[float]]] = []
    for m, tf in markets:
        f = features_for(m, tf)
        for e in label(strategy, f, spec=m.spec, costs=costs):
            pairs.append((e, row(f, e.at, e.signal)))
    pairs.sort(key=lambda p: p[0].time)
    ev = [p[0] for p in pairs]
    X = np.asarray([p[1] for p in pairs], float) if pairs else np.zeros((0, len(FEATURES)))
    return ev, X


def baseline(strategy: Strategy, f: Features, spec: SymbolSpec | None) -> MetaModel:
    """The base-rate fallback from the ideas this strategy made on the bars at hand."""
    events = label(strategy, f, spec=spec)
    return train(events, np.zeros((len(events), len(FEATURES))), settings=MetaSettings(min_events=10**9),
                 strategy=strategy.id)  # fmt: skip


class ModelStore:
    """Fitted meta-label models, one file per strategy (``models/<strategy>.joblib`` in the data folder). Only
    files this app wrote are ever loaded."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._cache: dict[str, tuple[float, MetaModel]] = {}

    def path(self, strategy_id: str) -> Path:
        return self.folder / f"{strategy_id.replace(':', '_')}.joblib"

    def save(self, model: MetaModel) -> Path:
        import joblib

        self.folder.mkdir(parents=True, exist_ok=True)
        p = self.path(model.strategy)
        joblib.dump(model, p)
        self._cache.pop(model.strategy, None)
        return p

    def load(self, strategy_id: str) -> MetaModel | None:
        p = self.path(strategy_id)
        if not p.exists():
            return None
        mtime = p.stat().st_mtime
        hit = self._cache.get(strategy_id)
        if hit is not None and hit[0] == mtime:
            return hit[1]
        import joblib

        try:
            model = joblib.load(p)
        except Exception:  # a file from an older version: ignore it, the base rate is used
            return None
        if not isinstance(model, MetaModel):
            return None
        self._cache[strategy_id] = (mtime, model)
        return model

    def all(self) -> list[MetaModel]:
        out = []
        for p in sorted(self.folder.glob("*.joblib")) if self.folder.exists() else []:
            m = self.load(p.stem)
            if m is not None:
                out.append(m)
        return out


def estimate(strategy: Strategy, f: Features, s: Signal, spec: SymbolSpec | None,
             store: ModelStore | None = None) -> tuple[ProbEstimate, MetaModel]:  # fmt: skip
    """P(win) for one live idea: the meta-label model when it is switched on, else the base rate."""
    model = store.load(strategy.id) if store is not None else None
    if model is None or not model.active:
        base = baseline(strategy, f, spec)
        if model is not None:  # a trained model that is off still knows the long-run win rates
            base = model if model.n >= base.n else base
        model = base
    x = row(f, s.at, s)
    target_r = x[FEATURES.index("target_r")]
    return model.estimate(x, f.regime.label(s.at), target_r=target_r), model


def decide(p: ProbEstimate, margin: float = MARGIN) -> tuple[bool, str]:
    """Skip when even the cautious end of the estimate is below breakeven after costs plus a margin."""
    need = p.breakeven_after_costs + margin
    if p.low < need:
        return False, (f"Skipped: the cautious estimate {p.low:.0%} is below the {math.ceil(need * 100)}% it needs "
                       f"(breakeven after costs {math.ceil(p.breakeven_after_costs * 100)}% plus {margin:.0%}).")  # fmt: skip
    return True, ""


def card_text(p: ProbEstimate, live: LiveReliability | None = None) -> str:
    """'52-57% · 1,340 similar setups · needs 36% to break even · model checked live: 54% when it said 55%'."""
    how = "model" if p.method == "metalabel" else "plain win rate"
    parts = [p.band(), f"{p.n:,} similar setups", f"needs {math.ceil(p.breakeven_after_costs * 100)}% to break even",
             how]  # fmt: skip
    if live is not None and live.n:
        parts.append(live.text())
    return " · ".join(parts)
