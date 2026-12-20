"""T27: volatility forecasts, conformal ranges, triple-barrier labels, features, meta-labelling, calibration."""

from __future__ import annotations

import itertools
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from app.domain import Timeframe
from app.domain.signals import ProbEstimate
from app.lab.backtest.engine import Market, features_for
from app.lab.registry import LabRegistry
from app.predict import monitor
from app.predict.calibration import (
    BootCalibrator,
    Calibrator,
    brier_skill,
    method_for,
    reliability,
    reliability_ok,
    wilson,
)
from app.predict.features import FEATURES, row
from app.predict.labels import Event, label, triple_barrier
from app.predict.metalabel import breakeven, purged_folds, signal_breakeven, train
from app.predict.ranges import conformal_path, price_range
from app.predict.service import ModelStore, card_text, dataset, decide, estimate
from app.predict.sizing import kelly, risk_fraction
from app.predict.volatility import forecast, qlike
from app.strategies import Signal
from app.strategies.library.trend import TurtleBreakout
from tests.factories import eurusd, xauusd
from tests.lab.test_backtest import walk

T0 = datetime(2010, 1, 1, tzinfo=UTC)


def garch_bars(
    n: int = 3000, seed: int = 0, w: float = 2e-6, a: float = 0.08, b: float = 0.9
) -> pd.DataFrame:
    """Daily bars whose returns follow GARCH(1,1): volatility clusters, so it is forecastable."""
    rng = np.random.default_rng(seed)
    s2 = w / (1 - a - b)
    r = np.empty(n)
    for t in range(n):
        r[t] = math.sqrt(s2) * rng.standard_normal()
        s2 = w + a * r[t] ** 2 + b * s2
    c = 100 * np.exp(np.cumsum(r))
    o = np.r_[100.0, c[:-1]]
    span = np.abs(r) + np.abs(rng.normal(0, math.sqrt(w / (1 - a - b)) * 0.5, n))
    h, lo = np.maximum(o, c) * np.exp(span * 0.5), np.minimum(o, c) * np.exp(-span * 0.5)
    ts = pd.date_range(T0, periods=n, freq="D")
    return pd.DataFrame({"ts_open": ts, "open": o, "high": h, "low": lo, "close": c, "volume": 1.0})


# ---------------------------------------------------------------- volatility and ranges


def test_volatility_model_beats_the_20_bar_baseline_on_clustered_volatility() -> None:
    vf = forecast(garch_bars())
    assert vf.beats_baseline and vf.model in ("garch", "ewma", "har")
    assert vf.qlike[vf.model] < vf.baseline_qlike
    assert vf.sigma[20] > vf.sigma[5] > vf.sigma[1] > 0
    # i.i.d. returns: nothing to forecast, so the baseline usually stays (and it is never worse than it)
    flat = garch_bars(seed=3, a=0.0, b=0.0, w=1e-4)
    vf2 = forecast(flat)
    assert vf2.qlike[vf2.model] <= vf2.baseline_qlike
    assert qlike(np.array([1.0]), np.array([1.0])) < qlike(np.array([1.0]), np.array([4.0]))


@pytest.mark.parametrize("h", [1, 5, 20])
def test_conformal_80_percent_ranges_cover_76_to_84_percent(h: int) -> None:
    df = garch_bars(4000, seed=h)
    pr = price_range(df, horizon=h, level=0.8)
    assert pr.coverage is not None and 0.76 <= pr.coverage <= 0.84
    assert pr.low < pr.last_close < pr.high and pr.n > 3000
    assert "80% range for the next" in pr.text(2)


def test_conformal_adapts_when_the_volatility_model_is_badly_wrong() -> None:
    c = garch_bars(3000, seed=9)["close"].to_numpy()
    sigma = np.full(c.size, 1e-4)  # a forecast ten times too small
    _, hit = conformal_path(c, sigma, 1, 0.8)
    done = hit[np.isfinite(hit)]
    assert 0.76 <= done.mean() <= 0.84


# ---------------------------------------------------------------- labels


def _bars(rows: list[tuple[float, float, float, float]]) -> tuple[Any, Any, Any, Any]:
    a = np.array(rows, float)
    return a[:, 0], a[:, 1], a[:, 2], a[:, 3]


def test_triple_barrier_cases() -> None:
    # target first
    o, h, lo, c = _bars([(100, 101, 99.5, 100.5), (100.5, 103, 100.2, 102.5)])
    r = triple_barrier(o, h, lo, c, fill_bar=0, entry=100, side=1, stop=99, target=102)
    assert (r.reason, r.exit_price, r.r) == ("target", 102, 2.0)
    # stop first
    o, h, lo, c = _bars([(100, 100.5, 99.5, 100), (100, 100.2, 98.5, 99)])
    assert triple_barrier(o, h, lo, c, fill_bar=0, entry=100, side=1, stop=99, target=102).reason == "stop"
    # time-out at the close of the last allowed bar
    o, h, lo, c = _bars([(100, 100.5, 99.5, 100.2)] * 5)
    r = triple_barrier(o, h, lo, c, fill_bar=0, entry=100, side=1, stop=99, target=102, max_bars=3)
    assert (r.reason, r.exit_bar, r.r) == ("time", 2, pytest.approx(0.2))
    # gap through the stop fills at the open, worse than the stop
    o, h, lo, c = _bars([(100, 100.5, 99.5, 100), (97, 97.5, 96, 97)])
    r = triple_barrier(o, h, lo, c, fill_bar=0, entry=100, side=1, stop=99, target=102)
    assert (r.reason, r.exit_price, r.r) == ("stop", 97, -3.0)
    # both barriers inside one bar: the stop is assumed first
    o, h, lo, c = _bars([(100, 100.5, 99.5, 100), (100, 103, 98, 101)])
    assert triple_barrier(o, h, lo, c, fill_bar=0, entry=100, side=1, stop=99, target=102).reason == "stop"
    # shorts, and the strategy's own exit at an open
    o, h, lo, c = _bars([(100, 100.5, 99.5, 100), (99, 99.5, 98.5, 99), (98, 98.5, 97.5, 98)])
    r = triple_barrier(o, h, lo, c, fill_bar=0, entry=100, side=-1, stop=101, target=95, exit_open=2)
    assert (r.reason, r.exit_price, r.r) == ("time", 98, 2.0)


def test_labels_and_features_from_a_real_strategy_run() -> None:
    m = Market(xauusd(), walk(5, 2000.0))
    f = features_for(m, Timeframe.D1)
    events = label(TurtleBreakout(), f, spec=m.spec)
    assert len(events) > 20
    assert all(e.cost_r > 0 and e.fill_bar == e.at + 1 and e.exit_bar >= e.fill_bar for e in events)
    assert {e.reason for e in events} <= {"stop", "target", "time"}
    x = row(f, events[0].at, events[0].signal)
    assert len(x) == len(FEATURES) and x[FEATURES.index("side")] in (1.0, -1.0)
    ev, X = dataset(TurtleBreakout(), [(m, Timeframe.D1), (Market(eurusd(), walk(7, 1.1)), Timeframe.D1)])
    assert X.shape == (len(ev), len(FEATURES)) and all(a.time <= b.time for a, b in itertools.pairwise(ev))


def test_features_have_no_look_ahead() -> None:
    """Features at t built from history cut at t equal the full-history ones."""
    df = walk(5, 2000.0, days=1200)
    full = features_for(Market(xauusd(), df), Timeframe.D1)
    events = label(TurtleBreakout(), full)
    checked = 0
    for e in events[2:8]:
        cut = features_for(Market(xauusd(), df.iloc[: e.at + 1].copy()), Timeframe.D1)
        a, b = np.array(row(full, e.at, e.signal)), np.array(row(cut, e.at, e.signal))
        assert np.allclose(a, b, equal_nan=True), dict(zip(FEATURES, zip(a, b, strict=True), strict=True))
        checked += 1
    assert checked >= 4


# ---------------------------------------------------------------- calibration


def test_wilson_interval_known_values() -> None:
    p, lo, hi = wilson(50, 100, level=0.95)
    assert p == 0.5 and lo == pytest.approx(0.4038, abs=1e-3) and hi == pytest.approx(0.5962, abs=1e-3)
    assert wilson(0, 10)[1] == 0.0 and wilson(10, 10)[2] == 1.0
    assert wilson(0, 0) == (0.5, 0.0, 1.0)


def test_calibrators_are_monotonic_and_chosen_by_sample_size() -> None:
    rng = np.random.default_rng(0)
    s = rng.random(20000)
    y = (rng.random(20000) < 0.2 + 0.5 * s).astype(float)
    for method in ("isotonic", "beta"):
        cal = Calibrator.fit(s, y, method)
        grid = np.linspace(0.01, 0.99, 50)
        p = cal.predict(grid)
        assert np.all(np.diff(p) >= -1e-9), method
        assert abs(cal.predict(0.5)[0] - 0.45) < 0.05
    assert (method_for(1500), method_for(500), method_for(100)) == ("isotonic", "beta", "none")
    boot = BootCalibrator.fit(s[:600], y[:600], runs=30)
    p, lo, hi = boot.predict(np.array([0.2, 0.8]))
    assert np.all(lo <= p) and np.all(p <= hi) and np.all(hi - lo < 0.3)
    assert brier_skill(np.full(10, 0.5), np.array([0, 1] * 5), 0.5) == 0
    bands = reliability(np.array([0.52, 0.53, 0.71]), np.array([1, 0, 1]))
    assert [b["n"] for b in bands] == [2, 1]


# ---------------------------------------------------------------- meta-labelling


def _events(n: int, p_of: Any, seed: int = 0) -> tuple[list[Event], np.ndarray[Any, Any]]:
    rng = np.random.default_rng(seed)
    X = rng.normal(size=(n, len(FEATURES)))
    X[:, FEATURES.index("spread_ratio")] = rng.uniform(0.5, 2.0, n)
    ev = []
    sig = Signal(strategy_id="t", strategy_name="t", symbol="EURUSD", timeframe="H1", side="buy", at=0, entry=1.0,
                 stop=0.99, targets=[1.012])  # fmt: skip
    for i in range(n):
        t = T0 + timedelta(hours=6 * i)
        win = rng.random() < p_of(X[i])
        ev.append(Event(strategy="t", symbol="EURUSD", timeframe="H1", at=i, time=t, fill_bar=i + 1, exit_bar=i + 4,
                        exit_time=t + timedelta(hours=12), side=1, entry=1.0, stop=0.99, target=1.012,
                        reason="target" if win else "stop", r=1.2 if win else -1.0, cost_r=0.0, regime="range",
                        signal=sig))  # fmt: skip
    return ev, X


INFO = FEATURES.index("efficiency")


def test_metalabel_recovers_a_known_probability() -> None:
    reg = LabRegistry()
    ev, X = _events(30000, lambda x: 0.55 if x[INFO] > 0 else 0.45)
    m = train(ev, X, registry=reg)
    assert m.enabled and m.active, m.reason
    assert reg.trial_count("metalabel:t", "pooled") == 1
    rng = np.random.default_rng(42)
    probe = rng.normal(size=(400, len(FEATURES)))
    probe[:, FEATURES.index("spread_ratio")] = 1.0
    up = [m.estimate(x).point for x in probe if x[INFO] > 0]
    down = [m.estimate(x).point for x in probe if x[INFO] <= 0]
    assert abs(np.mean(up) - 0.55) <= 0.03 and abs(np.mean(down) - 0.45) <= 0.03
    est = m.estimate(probe[0])
    assert est.method == "metalabel" and est.low <= est.point <= est.high and est.n > 1000
    # out-of-sample reliability: every band with 30+ ideas within 5 points of what it predicted
    bands = [b for b in m.report["reliability"] if b["n"] >= 30]
    assert bands and reliability_ok(bands) and m.report["checks"]["reliability"]
    big = [b for b in bands if b["n"] >= 400]  # where 5 points is measurable, it holds outright
    assert big and all(abs(b["predicted"] - b["realised"]) <= 0.05 for b in big)


def test_metalabel_finds_no_edge_in_noise_and_falls_back_to_the_base_rate() -> None:
    ev, X = _events(3000, lambda x: 0.5, seed=1)
    m = train(ev, X)
    assert m.report["brier_skill"] <= 0 or not m.enabled
    assert not m.active
    est = m.estimate(X[0], "range")
    assert est.method == "baserate" and est.n == 3000 and abs(est.point - 0.5) < 0.03


def test_metalabel_needs_enough_ideas_and_purges_overlaps() -> None:
    ev, X = _events(300, lambda x: 0.5)
    m = train(ev, X)
    assert not m.enabled and "needs 500" in m.reason
    t_in = np.arange(100, dtype=float)
    t_out = t_in + 5
    for tr, te in purged_folds(t_in, t_out, 4, embargo=5):
        assert tr.size == 0 or t_out[tr].max() < t_in[te].min() - 5
    assert breakeven(np.array([2.0, -1.0, -1.0])) == pytest.approx(1 / 3)
    assert signal_breakeven(2.0, 0.1, 0.4) == pytest.approx(1.1 / 3)


# ---------------------------------------------------------------- the service


def test_skip_rule_card_text_and_live_estimate(tmp_path: Path) -> None:
    p = ProbEstimate(point=0.55, low=0.52, high=0.57, n=1340, method="metalabel", breakeven_after_costs=0.355)
    assert decide(p) == (True, "")
    assert card_text(p, monitor.check([0.55] * 60, [True] * 32 + [False] * 28)).startswith(
        "50-60% · 1,340 similar setups · needs 36% to break even · model · model checked live: 53% when it said 55%"
    )
    low = p.model_copy(update={"low": 0.36, "point": 0.40})
    ok, why = decide(low)
    assert not ok and "below the 39%" in why
    m = Market(xauusd(), walk(5, 2000.0))
    f = features_for(m, Timeframe.D1)
    sig = label(TurtleBreakout(), f, spec=m.spec)[-1].signal
    est, model = estimate(TurtleBreakout(), f, sig, m.spec, ModelStore(tmp_path))
    assert est.method == "baserate" and est.n == model.n > 20
    store = ModelStore(tmp_path)
    store.save(model)
    assert store.load("s1_turtle") is not None and len(store.all()) == 1


def test_live_reliability_demotes_a_model_that_drifts() -> None:
    fine = monitor.check([0.55] * 80, [True] * 44 + [False] * 36)
    assert not fine.demote and fine.n == 80
    bad = monitor.check([0.6] * 80, [True] * 30 + [False] * 50)
    assert bad.demote and bad.z < -2
    assert not monitor.check([0.6] * 30, [False] * 30).demote  # under 50 trades: too early to judge


def test_kelly_sizing_only_in_stage_b() -> None:
    p = ProbEstimate(point=0.6, low=0.55, high=0.65, n=900, method="metalabel", breakeven_after_costs=0.4)
    assert kelly(0.55, 1.5) == pytest.approx(0.55 - 0.45 / 1.5)
    assert risk_fraction(0.005, p, 1.5, stage_b=False, cap=0.01) == 0.005
    assert risk_fraction(0.005, p, 1.5, stage_b=True, cap=0.01) == pytest.approx(0.0075)  # capped at 1.5x
    weak = p.model_copy(update={"low": 0.41})
    assert risk_fraction(0.005, weak, 1.5, stage_b=True, cap=0.01) == pytest.approx(0.0025)  # floor 0.5x
    assert risk_fraction(0.008, p, 1.5, stage_b=True, cap=0.01) == 0.01  # hard cap wins
