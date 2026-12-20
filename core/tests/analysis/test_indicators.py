from __future__ import annotations

import math
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.analysis.indicators import (
    CATALOG,
    HAVE_NUMBA,
    compute,
    pivot_period_for,
    prior_period_pivots,
    volume_quality,
)
from app.analysis.indicators import functions as fn
from app.analysis.indicators import streaming as s
from app.domain import Timeframe
from tests.analysis import reference as ref
from tests.data.helpers import make_bars


def bars(n: int = 600, seed: int = 7, tf: Timeframe = Timeframe.H1) -> pd.DataFrame:
    start = datetime(2025, 1, 6, tzinfo=UTC)
    df = make_bars(start, start + tf.delta * n, tf, seed=seed, vol=0.002)
    df["real_volume"] = np.random.default_rng(seed).uniform(1, 100, len(df))
    return df


def close_enough(a: Any, b: Any, rel: float = 1e-9) -> None:
    a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    assert a.shape == b.shape
    assert np.array_equal(np.isnan(a), np.isnan(b)), "NaN positions differ"
    ok = ~np.isnan(a)
    np.testing.assert_allclose(a[ok], b[ok], rtol=rel, atol=1e-12)


DF = bars()
H, L, C = (DF[c].to_list() for c in ("high", "low", "close"))
V = DF["real_volume"].to_list()


# ---------------------------------------------------------------- published example


def test_rsi_converges_to_wilder_worked_example() -> None:
    """StockCharts' RSI worksheet (14 periods): 70.53, 66.32, 66.55 … Our first value differs by 0.07 because
    the seed average differs slightly (the worksheet works with rounded numbers); the gap must then shrink
    the way Wilder smoothing forgets its start (×13/14 per bar). This is why warm-up bars matter."""
    closes = [
        44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28,
        46.00, 46.03, 46.41, 46.22, 45.64, 46.21, 46.25, 45.71, 46.45, 45.78, 45.35, 44.03, 44.18, 44.22, 44.57,
        43.42, 42.66, 43.13,
    ]  # fmt: skip
    expected = [
        70.53,
        66.32,
        66.55,
        69.41,
        66.36,
        57.97,
        62.93,
        63.26,
        56.06,
        62.38,
        54.71,
        50.42,
        39.99,
        41.46,
        41.87,
        45.46,
        37.30,
        33.08,
        37.77,
    ]
    got = fn.rsi(closes, 14)
    assert np.isnan(got[:14]).all()
    gap = np.abs(got[14:] - np.array(expected))
    assert gap[0] < 0.08 and gap[-1] < 0.03
    assert np.all(gap < 0.08)


# ---------------------------------------------------------------- against naive reference formulas


@pytest.mark.parametrize(
    ("ours", "theirs"),
    [
        (lambda: fn.sma(C, 20), lambda: ref.sma(C, 20)),
        (lambda: fn.ema(C, 50), lambda: ref.ema(C, 50)),
        (lambda: fn.rma(C, 14), lambda: ref.rma(C, 14)),
        (lambda: fn.rsi(C, 14), lambda: ref.rsi(C, 14)),
        (lambda: fn.rsi(C, 2), lambda: ref.rsi(C, 2)),
        (lambda: fn.atr(H, L, C, 14), lambda: ref.atr(H, L, C, 14)),
        (lambda: fn.true_range(H, L, C), lambda: ref.tr(H, L, C)),
        (lambda: fn.dmi(H, L, C)["plus_di"], lambda: ref.dmi(H, L, C, 14, 14)[0]),
        (lambda: fn.dmi(H, L, C)["minus_di"], lambda: ref.dmi(H, L, C, 14, 14)[1]),
        (lambda: fn.dmi(H, L, C)["adx"], lambda: ref.dmi(H, L, C, 14, 14)[2]),
        (lambda: fn.bollinger(C)["upper"], lambda: ref.bollinger(C, 20, 2.0)[0]),
        (lambda: fn.bollinger(C)["lower"], lambda: ref.bollinger(C, 20, 2.0)[1]),
        (lambda: fn.stochastic(H, L, C)["k_raw"], lambda: ref.stoch_k_raw(H, L, C, 14)),
        (lambda: fn.stochastic(H, L, C)["k"], lambda: ref.sma(ref.stoch_k_raw(H, L, C, 14)[13:], 3)),
        (lambda: fn.donchian(H, L, 20)["upper"], lambda: ref.donchian_upper(H, 20)),
        (lambda: fn.obv(C, V), lambda: ref.obv(C, V)),
        (lambda: fn.macd(C)["macd"], lambda: np.array(ref.ema(C, 12)) - np.array(ref.ema(C, 26))),
    ],
    ids=lambda f: "",
)
def test_matches_reference_formula(ours: Callable[[], Any], theirs: Callable[[], Any]) -> None:
    a, b = np.asarray(ours(), dtype=float), np.asarray(theirs(), dtype=float)
    if len(b) < len(a):  # reference computed on the valid tail only
        a = a[len(a) - len(b) :]
    close_enough(a, b, rel=1e-9)


def test_williams_r_is_the_stochastic_flipped() -> None:
    close_enough(fn.williams_r(H, L, C), fn.stochastic(H, L, C, 14, 1, 1)["k_raw"] - 100)


def test_psar_basic_behaviour() -> None:
    sar = fn.psar(H, L, C)
    h, lo = np.array(H), np.array(L)
    assert np.isnan(sar[0])
    below = sar[2:] < lo[2:]
    above = sar[2:] > h[2:]
    assert np.all(below | above)  # dots are always on one side of the bar
    # never inside the previous two bars' range on the side it trails
    for i in range(3, len(sar)):
        if sar[i] < lo[i]:
            assert sar[i] <= min(lo[i - 1], lo[i - 2]) + 1e-12
        else:
            assert sar[i] >= max(h[i - 1], h[i - 2]) - 1e-12


def test_vwap_resets_each_session() -> None:
    session = (np.arange(len(C)) // 24).astype(np.int64)
    v = fn.vwap(H, L, C, V, session)
    tp = (np.array(H) + np.array(L) + np.array(C)) / 3
    assert v[0] == pytest.approx(tp[0]) and v[24] == pytest.approx(tp[24])
    assert v[30] == pytest.approx(float(np.sum(tp[24:31] * np.array(V[24:31])) / np.sum(V[24:31])))
    av = fn.anchored_vwap(H, L, C, V, 100)
    assert np.isnan(av[99]) and av[100] == pytest.approx(tp[100])


def test_ichimoku_now_values_are_the_lagged_spans() -> None:
    ich = fn.ichimoku(H, L, C)
    close_enough(ich["span_a_now"][25:], ich["span_a"][:-25])
    hh, ll = max(H[:9]), min(L[:9])
    assert ich["tenkan"][8] == pytest.approx((hh + ll) / 2)


def test_realized_vol_and_percent_rank() -> None:
    rv = fn.realized_vol(C, 20, 252 * 24)
    logret = np.diff(np.log(C))
    assert rv[20] == pytest.approx(np.std(logret[:20], ddof=1) * math.sqrt(252 * 24))
    pr = fn.percent_rank([1, 2, 3, 4, 5, 3], 5)
    assert pr[5] == pytest.approx(60.0)  # 1, 2, 3 of the previous five are <= 3


def test_fractals_are_confirmed_late() -> None:
    h = [1, 2, 5, 2, 1, 1, 1]
    lo = [1, 1, 1, 1, 1, 0.5, 1]
    f = fn.fractal_swings(h, lo, 2)
    assert np.isnan(f["swing_high"][2]) and f["swing_high"][4] == 5 and f["swing_high_bar"][4] == 2


# ---------------------------------------------------------------- levels


def test_pivot_formulas() -> None:
    std = fn.pivot_levels([110.0], [90.0], [105.0])
    assert std["p"][0] == pytest.approx(305 / 3)
    assert std["r1"][0] == pytest.approx(2 * 305 / 3 - 90) and std["s2"][0] == pytest.approx(305 / 3 - 20)
    fib = fn.pivot_levels([110.0], [90.0], [105.0], method="fibonacci")
    assert fib["r2"][0] == pytest.approx(305 / 3 + 0.618 * 20)
    dm = fn.pivot_levels([110.0], [90.0], [105.0], [100.0], method="demark")  # close > open
    assert dm["p"][0] == pytest.approx((2 * 110 + 90 + 105) / 4)
    cam = fn.pivot_levels([110.0], [90.0], [105.0], method="camarilla")
    assert cam["r4"][0] == pytest.approx(105 + 20 * 1.1 / 2)


def test_prior_day_pivots_use_only_the_previous_day() -> None:
    m15 = make_bars(
        datetime(2025, 3, 3, tzinfo=UTC), datetime(2025, 3, 7, tzinfo=UTC), Timeframe.M15, fx_hours=True
    )
    piv = prior_period_pivots(m15, period="day", anchor="ny_close")
    # Tuesday's bars (NY day starting Mon 17:00 New York = 22:00 UTC) use Monday's full-day H/L/C
    mon = m15[
        (m15["ts_open"] >= pd.Timestamp("2025-03-02 22:00", tz="UTC"))
        & (m15["ts_open"] < pd.Timestamp("2025-03-03 22:00", tz="UTC"))
    ]
    i = m15.index[m15["ts_open"] == pd.Timestamp("2025-03-04 03:00", tz="UTC")][0]
    p = (mon["high"].max() + mon["low"].min() + mon["close"].iloc[-1]) / 3
    assert piv.loc[i, "p"] == pytest.approx(p)
    assert piv["p"].iloc[0] != piv["p"].iloc[0]  # first day: no previous day, NaN
    assert (
        pivot_period_for(Timeframe.M5) == "day"
        and pivot_period_for(Timeframe.H1) == "week"
        and pivot_period_for(Timeframe.D1) == "month"
    )


def test_fib_levels() -> None:
    lv = fn.fib_levels(100.0, 200.0, up=True)
    assert lv["ret_61.8"] == pytest.approx(138.2) and lv["ext_161.8"] == pytest.approx(261.8)


# ---------------------------------------------------------------- no lookahead


@pytest.mark.parametrize("key", [k for k in CATALOG if k not in ("vwap", "pivots", "fibonacci")])
def test_past_values_never_change_when_new_bars_arrive(key: str) -> None:
    full = compute(DF, key)
    for cut in (150, 333, 599):
        part = compute(DF.iloc[:cut].reset_index(drop=True), key)
        close_enough(part.to_numpy(), full.iloc[:cut].to_numpy(), rel=0)


def test_warmup_values_are_hidden() -> None:
    out = compute(DF, "rsi")
    warm = CATALOG["rsi"].warmup_bars()
    assert out["rsi"].iloc[: warm - 1].isna().all() and out["rsi"].iloc[warm:].notna().all()
    assert set(compute(DF, "macd").columns) == {"macd_macd", "macd_signal", "macd_hist", "macd_ppo"}


def test_catalog_explains_everything() -> None:
    for info in CATALOG.values():
        assert len(info.explanation) > 60 and info.warmup_bars() >= 1, info.key
    assert {k for k, i in CATALOG.items() if i.family == "oscillator"} == {"rsi", "stochastic", "williams_r"}
    assert volume_quality("fx") == "tick" and volume_quality("crypto_perp") == "real"


# ---------------------------------------------------------------- batch == streaming


@settings(max_examples=25, deadline=None)
@given(seed=st.integers(0, 10_000), n=st.integers(2, 30))
def test_streaming_equals_batch(seed: int, n: int) -> None:
    df = bars(300, seed)
    h, lo, c, v = (df[col].to_numpy() for col in ("high", "low", "close", "real_volume"))
    session = (np.arange(len(c)) // 24).astype(np.int64)
    batch: dict[str, Any] = {
        "ema": fn.ema(c, n),
        "rma": fn.rma(c, n),
        "sma": fn.sma(c, n),
        "rsi": fn.rsi(c, n),
        "atr": fn.atr(h, lo, c, n),
        "macd": fn.macd(c, n, 2 * n, 9)["hist"],
        "adx": fn.dmi(h, lo, c, n, n)["adx"],
        "bb": fn.bollinger(c, n)["pct_b"],
        "stoch": fn.stochastic(h, lo, c, n, 3, 3)["d"],
        "don": fn.donchian(h, lo, n)["lower"],
        "psar": fn.psar(h, lo, c),
        "obv": fn.obv(c, v),
        "vwap": fn.vwap(h, lo, c, v, session),
    }
    live = {
        "ema": s.Ema(n),
        "rma": s.Rma(n),
        "sma": s.Sma(n),
        "rsi": s.Rsi(n),
        "atr": s.Atr(n),
        "macd": s.Macd(n, 2 * n, 9),
        "adx": s.Dmi(n, n),
        "bb": s.Bollinger(n),
        "stoch": s.Stochastic(n, 3, 3),
        "don": s.Donchian(n),
        "psar": s.Psar(),
        "obv": s.Obv(),
        "vwap": s.Vwap(),
    }
    got: dict[str, list[float]] = {k: [] for k in live}
    nan = float("nan")
    for i in range(len(c)):
        got["ema"].append(live["ema"].update(c[i]))
        got["rma"].append(live["rma"].update(c[i]))
        got["sma"].append(live["sma"].update(c[i]))
        got["rsi"].append(live["rsi"].update(c[i]))
        got["atr"].append(live["atr"].update(h[i], lo[i], c[i]))
        got["macd"].append(live["macd"].update(c[i])["hist"])
        got["adx"].append(live["adx"].update(h[i], lo[i], c[i])["adx"])
        got["bb"].append(live["bb"].update(c[i]).get("pct_b", nan))
        got["stoch"].append(live["stoch"].update(h[i], lo[i], c[i]).get("d", nan))
        got["don"].append(live["don"].update(h[i], lo[i]).get("lower", nan))
        got["psar"].append(live["psar"].update(h[i], lo[i], c[i]))
        got["obv"].append(live["obv"].update(c[i], v[i]))
        got["vwap"].append(live["vwap"].update(h[i], lo[i], c[i], v[i], int(session[i])))
    for key in live:
        close_enough(got[key], batch[key], rel=1e-9)


# ---------------------------------------------------------------- speed


@pytest.mark.skipif(not HAVE_NUMBA, reason="speed target assumes numba (pip install -e core[fast])")
def test_one_million_bars_twenty_indicators_under_two_seconds() -> None:
    n = 1_000_000
    rng = np.random.default_rng(0)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.001, n)))
    h, lo = c * 1.001, c * 0.999
    v = rng.uniform(1, 10, n)
    session = (np.arange(n) // 1440).astype(np.int64)
    jobs: list[Callable[[], Any]] = [
        lambda: fn.sma(c, 20), lambda: fn.sma(c, 200), lambda: fn.ema(c, 20), lambda: fn.ema(c, 50),
        lambda: fn.ema(c, 200), lambda: fn.rsi(c, 14), lambda: fn.rsi(c, 2), lambda: fn.macd(c),
        lambda: fn.bollinger(c), lambda: fn.atr(h, lo, c), lambda: fn.dmi(h, lo, c), lambda: fn.stochastic(h, lo, c),
        lambda: fn.donchian(h, lo, 20), lambda: fn.donchian(h, lo, 55), lambda: fn.keltner(h, lo, c),
        lambda: fn.ichimoku(h, lo, c), lambda: fn.psar(h, lo, c), lambda: fn.vwap(h, lo, c, v, session),
        lambda: fn.obv(c, v), lambda: fn.realized_vol(c),
    ]  # fmt: skip
    small = slice(0, 1000)
    for job in jobs:  # compile first (numba caches compiled code on disk afterwards)
        _ = job
    fn.sma(c[small], 5), fn.ema(c[small], 5), fn.atr(h[small], lo[small], c[small])
    fn.psar(h[small], lo[small], c[small]), fn.vwap(h[small], lo[small], c[small], v[small], session[small])
    fn.bollinger(c[small]), fn.stochastic(h[small], lo[small], c[small]), fn.realized_vol(c[small])
    elapsed = float("inf")
    for _ in range(3):  # best of 3: a busy machine must not fail the test
        t0 = time.perf_counter()
        for job in jobs:
            job()
        elapsed = min(elapsed, time.perf_counter() - t0)
    assert elapsed < 2.0, f"{elapsed:.2f}s"
