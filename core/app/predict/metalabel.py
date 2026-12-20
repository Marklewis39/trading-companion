"""Meta-labelling (T27): the strategy decides side, stop and target; a small model estimates P(win) for that one
idea, and the idea is skipped when even the cautious end of that estimate is below breakeven after costs.

Discipline (López de Prado 2018; Joubert 2022; Meyer, Barziy & Joubert 2023):

- shallow gradient-boosted trees (depth 3, 150 trees, at least 30 ideas per leaf, monotonic where the sign is
  known), pooled across symbols and timeframes;
- only trained with at least 500 labelled ideas and at most one feature per 25 of them;
- scores come from purged, embargoed walk-forward folds (an idea's whole holding period is kept out of the
  training data of the fold that tests it, plus one holding period after);
- probabilities are calibrated on those out-of-fold scores, and judged on later folds than they were fitted on;
- the model is switched on only if it beats the base rate (Brier skill > 0, and still > 0 at the 5th percentile
  of a paired bootstrap, so luck does not switch it on) and filtering with it raises both the
  net expectancy and the Deflated Sharpe of the trades against the bare strategy. Otherwise the base rate is used.
- every fit is a trial in the T14 registry.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import numpy as np

from app.domain.signals import ProbEstimate
from app.lab import stats
from app.lab.registry import LabRegistry
from app.predict.calibration import (
    BootCalibrator,
    brier,
    brier_skill,
    method_for,
    reliability,
    reliability_ok,
    wilson,
)
from app.predict.features import FEATURES, MONOTONIC
from app.predict.labels import Event

Arr = np.ndarray[Any, np.dtype[np.float64]]
REGIME_MIN = 30  # ideas a regime bucket needs before its own base rate is used


Idx = np.ndarray[Any, np.dtype[np.intp]]  # positions in an array


@dataclass(frozen=True)
class MetaSettings:
    min_events: int = 500
    events_per_feature: int = 25
    folds: int = 5
    margin: float = 0.03  # skip when P(win) low end < breakeven + 3 points
    max_depth: int = 3
    max_iter: int = 150
    min_leaf: int = 30  # raised to 1% of the ideas on big pools
    learning_rate: float = 0.05
    boot: int = 100
    min_kept: int = 30


def breakeven(r_net: Arr) -> float:
    """Win rate at which these trades break even after costs: avg loss / (avg win + avg loss), in R."""
    r = np.asarray(r_net, float)
    w, lo = r[r > 0], -r[r <= 0]
    if w.size == 0:
        return 1.0
    if lo.size == 0:
        return 0.0
    return float(lo.mean() / (w.mean() + lo.mean()))


def signal_breakeven(target_r: float, cost_r: float, fallback: float) -> float:
    """With a fixed target: wins pay target - costs, losses cost 1 + costs."""
    if target_r and target_r > 0:
        return min(1.0, (1 + cost_r) / (target_r + 1))
    return fallback


def purged_folds(t_in: Arr, t_out: Arr, k: int, embargo: float) -> list[tuple[Idx, Idx]]:
    """Walk-forward folds over ideas sorted by entry time: fold i tests chunk i and trains on earlier ideas whose
    exit came more than ``embargo`` before the test chunk starts (purged + embargoed)."""
    order = np.argsort(t_in, kind="stable")
    chunks = np.array_split(order, k + 1)
    out = []
    for i in range(1, k + 1):
        test = chunks[i]
        if test.size == 0:
            continue
        start = float(t_in[test].min())
        prior = np.concatenate(chunks[:i])
        train = prior[t_out[prior] < start - embargo]
        out.append((train, test))
    return out


def _classifier(s: MetaSettings, features: Sequence[str], n: int) -> Any:
    """Leaves hold at least 30 ideas, or 1% of them on big pools: fewer splits on noise."""
    from sklearn.ensemble import HistGradientBoostingClassifier

    leaf = max(s.min_leaf, n // 100)
    return HistGradientBoostingClassifier(max_depth=s.max_depth, max_iter=s.max_iter, min_samples_leaf=leaf,
                                          learning_rate=s.learning_rate, l2_regularization=1.0,
                                          monotonic_cst=[MONOTONIC.get(f, 0) for f in features],
                                          early_stopping=False, random_state=0)  # fmt: skip


@dataclass
class MetaModel:
    strategy: str
    enabled: bool
    reason: str
    breakeven: float
    wins: int
    n: int
    regimes: dict[str, tuple[int, int]]  # regime -> (wins, n)
    mean_cost_r: float
    features: tuple[str, ...] = FEATURES
    clf: Any = None
    cal: BootCalibrator | None = None
    n_cal: int = 0
    report: dict[str, Any] = field(default_factory=dict)
    trained_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    demoted: bool = False  # set by the live monitor: back to the base rate

    @property
    def active(self) -> bool:
        return self.enabled and not self.demoted and self.clf is not None and self.cal is not None

    def base_rate(self, regime: str | None = None) -> tuple[float, float, float, int]:
        wins, n = self.regimes.get(regime or "", (0, 0))
        if n < REGIME_MIN:
            wins, n = self.wins, self.n
        p, lo, hi = wilson(wins, n)
        return p, lo, hi, n

    def estimate(
        self, x: Sequence[float], regime: str | None = None, *, target_r: float = 0.0
    ) -> ProbEstimate:
        be = signal_breakeven(target_r, self.mean_cost_r, self.breakeven)
        if self.active:
            assert self.clf is not None and self.cal is not None
            score = float(self.clf.predict_proba(np.asarray([x], float))[0, 1])
            p, lo, hi = (float(v[0]) for v in self.cal.predict(score))
            return ProbEstimate(
                point=p, low=lo, high=hi, n=self.n_cal, method="metalabel", breakeven_after_costs=be
            )
        p, lo, hi, n = self.base_rate(regime)
        return ProbEstimate(point=p, low=lo, high=hi, n=n, method="baserate", breakeven_after_costs=be)


def _rates(events: Sequence[Event]) -> dict[str, tuple[int, int]]:
    out: dict[str, list[int]] = {}
    for e in events:
        w = out.setdefault(e.regime, [0, 0])
        w[0] += int(e.win)
        w[1] += 1
    return {k: (v[0], v[1]) for k, v in out.items()}


def train(events: Sequence[Event], X: Arr, *, settings: MetaSettings | None = None,
          registry: LabRegistry | None = None, strategy: str | None = None) -> MetaModel:  # fmt: skip
    """Fit, judge and (maybe) switch on the meta-label model for one strategy's pooled ideas."""
    st = settings or MetaSettings()
    sid = strategy or (events[0].strategy if events else "?")
    y = np.array([e.win for e in events], float)
    r_net = np.array([e.r_net for e in events], float)
    n, k = len(events), X.shape[1] if X.ndim == 2 else 0
    model = MetaModel(strategy=sid, enabled=False, reason="", breakeven=breakeven(r_net), wins=int(y.sum()), n=n,
                      regimes=_rates(events), mean_cost_r=float(np.mean([e.cost_r for e in events])) if n else 0.0)  # fmt: skip
    if n < st.min_events:
        model.reason = f"Only {n} past ideas to learn from (needs {st.min_events}): using the plain win rate."
        return model
    if k * st.events_per_feature > n:
        model.reason = (
            f"{k} features need {k * st.events_per_feature} ideas; there are {n}: using the plain win rate."
        )
        return model
    if len(set(y.tolist())) < 2:
        model.reason = "Every past idea ended the same way: nothing to learn."
        return model

    t_in = np.array([e.time.timestamp() for e in events], float)
    t_out = np.array([e.exit_time.timestamp() for e in events], float)
    embargo = float(np.median(t_out - t_in))
    folds = purged_folds(t_in, t_out, st.folds, embargo)
    oof = np.full(n, np.nan)
    base_oof = np.full(n, np.nan)
    be_oof = np.full(n, np.nan)
    fold_of = np.full(n, -1)
    for i, (tr, te) in enumerate(folds):
        if tr.size < st.min_leaf * 4 or len(set(y[tr].tolist())) < 2:
            continue
        clf = _classifier(st, FEATURES, int(tr.size))
        clf.fit(X[tr], y[tr])
        oof[te] = clf.predict_proba(X[te])[:, 1]
        base_oof[te] = y[tr].mean()
        be_oof[te] = breakeven(r_net[tr])
        fold_of[te] = i
    # honest calibrated probabilities: each fold calibrated on the folds before it
    p_cal = np.full(n, np.nan)
    for i in range(2, len(folds)):  # calibrate on at least two earlier folds
        te = np.where(fold_of == i)[0]
        prev = np.where((fold_of >= 0) & (fold_of < i))[0]
        if te.size == 0 or prev.size == 0:
            continue
        bc = BootCalibrator.fit(oof[prev], y[prev], runs=30, seed=i)
        p_cal[te] = bc.predict(oof[te])[0] if bc.main.method != "none" else base_oof[te]
    ev = np.isfinite(p_cal)
    if ev.sum() < st.min_kept * 2:
        model.reason = "Too few out-of-sample ideas to judge the model: using the plain win rate."
        return model
    pe, ye, be, rn = p_cal[ev], y[ev], be_oof[ev], r_net[ev]
    bss = brier_skill(pe, ye, base_oof[ev])
    # is the improvement over the base rate more than luck? paired bootstrap of the Brier difference
    gain = (base_oof[ev] - ye) ** 2 - (pe - ye) ** 2
    rng = np.random.default_rng(0)
    boot = rng.choice(gain, size=(500, gain.size), replace=True).mean(1)
    bss_p05 = float(np.percentile(boot, 5)) / max(float(np.mean((base_oof[ev] - ye) ** 2)), 1e-12)
    keep = pe >= be + st.margin
    bare_exp, kept_exp = float(rn.mean()), float(rn[keep].mean()) if keep.sum() else -math.inf
    fam = f"metalabel:{sid}"
    n_trials = (registry.trial_count(fam, "pooled") + 1) if registry is not None else 1
    srs = registry.trial_sharpes(fam, "pooled") if registry is not None else []
    var = float(np.var(srs, ddof=1)) if len(srs) > 1 else 0.0
    dsr_bare, _ = stats.dsr(rn, n_trials, var)
    dsr_kept, _ = stats.dsr(rn[keep], n_trials, var) if keep.sum() > 2 else (0.0, 0.0)
    sr_kept = stats.sharpe(rn[keep]) if keep.sum() > 2 else -math.inf
    checks = {"brier_skill": bss > 0 and bss_p05 > 0, "expectancy": keep.sum() >= st.min_kept and kept_exp > bare_exp,
              # both DSRs can sit at 1.0 on big samples: then the Sharpe being deflated decides
              "reliability": reliability_ok(reliability(pe, ye)),
              "deflated_sharpe": dsr_kept > dsr_bare + 1e-9
              or (dsr_kept >= dsr_bare - 1e-9 and sr_kept > stats.sharpe(rn))}  # fmt: skip
    model.report = {
        "events": n, "evaluated": int(ev.sum()), "brier": brier(pe, ye), "brier_base": brier(base_oof[ev], ye),
        "brier_skill": bss, "brier_skill_p05": bss_p05, "kept": int(keep.sum()), "expectancy_bare": bare_exp, "expectancy_kept": kept_exp,
        "dsr_bare": dsr_bare, "dsr_kept": dsr_kept, "trials": n_trials, "checks": checks,
        "reliability": reliability(pe, ye), "calibration": method_for(int(np.isfinite(oof).sum())),
    }  # fmt: skip
    if registry is not None:
        body = {"strategy": sid, "n": n, "features": FEATURES, "settings": st.__dict__,
                "times": hashlib.sha256(t_in.tobytes()).hexdigest()[:16]}  # fmt: skip
        fp = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:20]
        sr = stats.sharpe(rn[keep]) if keep.sum() > 2 else 0.0
        registry.log_trial(fingerprint=fp, strategy=fam, params={"settings": st.__dict__}, symbols=sorted({e.symbol for e in events}),
                           timeframe="pooled", start=events[0].time, end=events[-1].time, sharpe=sr,
                           sharpe_annual=None, trades=int(keep.sum()), source="metalabel")  # fmt: skip

    # final fit on everything; calibrator on all out-of-fold scores
    ok = np.isfinite(oof)
    model.clf = _classifier(st, FEATURES, n).fit(X, y)
    model.cal = BootCalibrator.fit(oof[ok], y[ok], runs=st.boot)
    model.n_cal = int(ok.sum())
    if model.cal.main.method == "none":
        model.enabled, model.reason = False, f"Only {model.n_cal} out-of-sample scores: too few to calibrate."
    elif all(checks.values()):
        model.enabled = True
        model.reason = (f"Beats the plain win rate (Brier skill {bss:+.3f}) and filtering raised net expectancy from "
                        f"{bare_exp:+.2f} R to {kept_exp:+.2f} R out of sample.")  # fmt: skip
    else:
        failed = [k_ for k_, v in checks.items() if not v]
        model.reason = ("Not used: out of sample it did not improve " + ", ".join(f.replace("_", " ") for f in failed)
                        + ". Using the plain win rate.")  # fmt: skip
    return model
