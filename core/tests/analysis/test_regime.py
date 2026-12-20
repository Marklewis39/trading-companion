"""T11: regime classifier, HMM filter and multi-timeframe context."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from app.analysis.mtf import MTFBuilder, build, resample_stack, stack_for
from app.analysis.regime import (
    RegimeReader,
    RegimeSettings,
    Thresholds,
    allows,
    choppiness,
    classify,
    efficiency_ratio,
    ema_slope_atr,
    filtered_walk_forward,
    fit,
    hurst,
)
from app.domain import Timeframe
from tests.data.helpers import make_bars

T0 = datetime(2025, 1, 6, tzinfo=UTC)


def walk(n: int, seed: int, drift: float = 0.0, step: float = 1.0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    c = 1000 + np.cumsum(rng.normal(drift, step, n))
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({
        "ts_open": [T0 + timedelta(hours=i) for i in range(n)],
        "open": o,
        "high": np.maximum(o, c) + np.abs(rng.normal(0, 0.5 * step, n)),
        "low": np.minimum(o, c) - np.abs(rng.normal(0, 0.5 * step, n)),
        "close": c,
    })  # fmt: skip


def ranging(n: int, seed: int) -> pd.DataFrame:
    """Mean-reverting prices around 1000 (each bar pulls 30% back toward the middle)."""
    rng = np.random.default_rng(seed)
    c = np.empty(n)
    c[0] = 1000.0
    for i in range(1, n):
        c[i] = c[i - 1] - 0.3 * (c[i - 1] - 1000) + rng.normal(0, 1)
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame(
        {"open": o, "high": np.maximum(o, c) + 0.3, "low": np.minimum(o, c) - 0.3, "close": c}
    )


RAW = Thresholds(adx_trend=(25, 25), adx_range=(20, 20), er_trend=(0.35, 0.35), er_range=(0.2, 0.2),
                 chop_trend=(38.2, 38.2), chop_range=(61.8, 61.8), slope_trend=(0.1, 0.1), slope_range=(0.03, 0.03),
                 hurst_trend=(0.55, 0.55), hurst_range=(0.45, 0.45))  # fmt: skip


# ---------------------------------------------------------------- signals


def test_efficiency_ratio_is_one_on_a_straight_line_and_near_zero_on_back_and_forth() -> None:
    line = np.arange(50, dtype=float)
    zig = np.tile([0.0, 1.0], 25)
    assert np.allclose(efficiency_ratio(line, 10)[10:], 1.0)
    assert np.all(efficiency_ratio(zig, 10)[10:] <= 0.11)
    assert np.isnan(efficiency_ratio(line, 10)[:10]).all()


def test_choppiness_is_low_in_a_straight_move_and_high_when_sideways() -> None:
    n = 60
    up = np.arange(n, dtype=float)
    assert np.nanmax(choppiness(up + 0.6, up - 0.4, up + 0.5, 14)) < 38.2
    side = 100 + np.tile([0.0, 1.0], n // 2)
    assert np.nanmin(choppiness(side + 0.5, side - 0.5, side, 14)) > 61.8


def test_ema_slope_sign_follows_the_trend() -> None:
    up = np.arange(200, dtype=float)
    s = ema_slope_atr(up, np.ones(200), 50, 5)
    assert np.isnan(s[:55]).all() and np.all(s[60:] > 0.9)
    assert np.all(ema_slope_atr(-up, np.ones(200), 50, 5)[60:] < -0.9)


def test_hurst_is_about_half_on_a_random_walk_and_separates_trending_from_mean_reverting() -> None:
    rw = walk(4000, 1)["close"].to_numpy()
    assert 0.45 < np.nanmedian(hurst(rw)) < 0.55
    rng = np.random.default_rng(2)
    steps = np.zeros(4000)
    for i in range(1, 4000):
        steps[i] = 0.6 * steps[i - 1] + rng.normal()  # persistent steps
    assert np.nanmedian(hurst(1000 + np.cumsum(steps))) > 0.55
    assert np.nanmedian(hurst(ranging(4000, 3)["close"].to_numpy())) < 0.45


# ---------------------------------------------------------------- classifier


def test_a_steady_uptrend_is_called_trend_up_and_a_downtrend_trend_down() -> None:
    up = classify(walk(1500, 7, drift=0.6), digits=2)
    down = classify(walk(1500, 7, drift=-0.6), digits=2)
    assert np.mean([up.label(i) == "trend_up" for i in range(300, 1500)]) > 0.8
    assert np.mean([down.label(i) == "trend_down" for i in range(300, 1500)]) > 0.8
    assert up.tradeable(-1) and allows(["trend_up"], up) and not allows(["range"], up)


def test_mean_reverting_prices_are_called_range_and_mean_no_trade() -> None:
    r = classify(ranging(1500, 4), digits=2)
    labels = [r.label(i) for i in range(300, 1500)]
    assert labels.count("range") / len(labels) > 0.7
    assert not r.tradeable(-1) or r.label(-1) != "range"
    assert allows([], r)  # no declared regimes: any regime goes


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_hysteresis_keeps_random_walk_flips_low(seed: int) -> None:
    """Acceptance: at most 6 regime flips per 100 bars on a random walk (raw votes flip about 16 times)."""
    df = walk(5000, seed)
    with_h = classify(df, digits=2)
    raw = classify(df, RegimeSettings(dwell=0, thresholds=RAW), digits=2)
    assert with_h.flips() / 50 <= 6
    assert with_h.flips() * 2 < raw.flips()


def test_a_new_regime_is_held_for_the_dwell_time() -> None:
    r = classify(walk(5000, 5), RegimeSettings(dwell=8), digits=2)
    changes = [i for i in range(1, len(r)) if r.regime[i] != r.regime[i - 1]]
    assert changes and min(np.diff(changes)) > 8


def test_regimes_never_use_future_bars() -> None:
    df = walk(900, 9, drift=0.05)
    full = classify(df, digits=2)
    for t in (300, 451, 600, 777, 899):
        part = classify(df.iloc[: t + 1], digits=2)
        assert (part.regime[-1], int(part.direction[-1]), part.volatility[-1], bool(part.holding_ma20[-1])) == (
            full.regime[t], int(full.direction[t]), full.volatility[t], bool(full.holding_ma20[t]))  # fmt: skip
        assert part.regime == full.regime[: t + 1]


def test_volatility_state_rises_when_bars_get_wider() -> None:
    a, b = walk(600, 1, step=1.0), walk(100, 2, step=4.0)
    b[["open", "high", "low", "close"]] += a["close"].iloc[-1] - b["open"].iloc[0]
    r = classify(pd.concat([a, b], ignore_index=True), digits=2)
    assert r.volatility[620] in ("high", "extreme") and r.volatility[300] in ("low", "normal")


def test_volatile_trend_needs_closes_holding_the_20_sma_and_high_volatility() -> None:
    calm = walk(600, 3, drift=0.3, step=0.5)
    wild = walk(150, 4, drift=1.5, step=2.0)
    wild[["open", "high", "low", "close"]] += calm["close"].iloc[-1] - wild["open"].iloc[0]
    r = classify(pd.concat([calm, wild], ignore_index=True), digits=2)
    assert any(r.volatile_trend(i) for i in range(620, 750))
    assert allows(["volatile_trend"], r, next(i for i in range(620, 750) if r.volatile_trend(i)))


def test_streaming_reader_matches_a_batch_run_on_its_window() -> None:
    df = walk(700, 6)
    rd = RegimeReader(window=500, digits=2)
    for i, row in enumerate(df.to_dict("records")):
        lab = rd.update(row)
        if i in (499, 650, 699):
            assert lab == classify(df.iloc[max(0, i - 499) : i + 1], digits=2).label(-1)


# ---------------------------------------------------------------- HMM


def switching(n: int = 3000, seed: int = 1) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    state = np.zeros(n, dtype=int)
    for i in range(1, n):
        state[i] = state[i - 1] if rng.random() > 0.01 else 1 - state[i - 1]
    return rng.normal(0, np.where(state == 1, 3.0, 1.0)), state


def test_hmm_finds_the_calm_and_the_wild_state() -> None:
    x, state = switching()
    m = fit(x, 2)
    assert m.stds[0] == pytest.approx(1.0, rel=0.2) and m.stds[1] == pytest.approx(3.0, rel=0.2)
    p = m.filter(x)[:, m.high_vol_state]
    assert p[state == 1].mean() > 0.7 and p[state == 0].mean() < 0.3


def test_hmm_uses_forward_probabilities_only() -> None:
    """Acceptance: smoothed probabilities (which peek ahead) differ from filtered ones; filtered at t only uses x[:t+1]."""
    x, _ = switching(1500, 2)
    m = fit(x, 2)
    filt, smooth = m.filter(x), m.smooth(x)
    assert np.max(np.abs(filt - smooth)) > 0.2
    for t in (100, 700, 1499):
        assert np.allclose(m.filter(x[: t + 1])[-1], filt[t])
    wf = filtered_walk_forward(x, train=500, refit_every=500)
    assert np.isnan(wf[:500]).all() and np.isfinite(wf[500:]).all()
    assert np.allclose(filtered_walk_forward(x[:1100], train=500, refit_every=500), wf[:1100], equal_nan=True)


# ---------------------------------------------------------------- multi-timeframe


@pytest.fixture(scope="module")
def m15() -> pd.DataFrame:
    return make_bars(T0, T0 + timedelta(days=330), Timeframe.M15, seed=4, vol=0.004)


def test_mtf_context_is_identical_in_batch_and_replay(m15: pd.DataFrame) -> None:
    """Acceptance: the context at time t is the same whether built from all data or from data up to t only."""
    full = MTFBuilder("XAUUSD", resample_stack(m15, "swing", "metal"), "swing", digits=2, asset_class="metal")
    for days, minutes in ((220, 0), (240, 135), (271, 50), (300, 15), (329, 240)):
        at = T0 + timedelta(days=days, minutes=minutes)
        cut = m15[m15["ts_close"] <= at]
        part = build("XAUUSD", resample_stack(cut, "swing", "metal"), "swing", digits=2, asset_class="metal")
        whole = full.context(at)
        assert part.layers == whole.layers
        assert (part.ltf_shift_confirmed, part.support, part.resistance, part.price) == (
            whole.ltf_shift_confirmed, whole.support, whole.resistance, whole.price)  # fmt: skip
        assert part.summary() == whole.summary()


def test_higher_timeframes_are_read_from_their_last_closed_bar_only(m15: pd.DataFrame) -> None:
    ctx = MTFBuilder("EURUSD", resample_stack(m15, "swing", "fx"), "swing").context(
        T0 + timedelta(days=200, hours=13, minutes=30)
    )
    at = T0 + timedelta(days=200, hours=13, minutes=30)
    d1, h4, h1 = ctx.layers
    assert all(x.bar_close is not None and x.bar_close <= at for x in ctx.layers)
    assert at - h4.bar_close < timedelta(hours=4) and at - h1.bar_close < timedelta(hours=1)  # type: ignore[operator]
    assert d1.bar_close.hour in (21, 22)  # type: ignore[union-attr]  # FX day closes 17:00 New York


def test_crypto_days_close_at_midnight_utc(m15: pd.DataFrame) -> None:
    d1 = resample_stack(m15, "swing", "crypto_spot")[Timeframe.D1]
    assert set(d1["ts_close"].dt.hour) == {0}


def test_bias_modes_and_presets(m15: pd.DataFrame) -> None:
    frames = resample_stack(m15, "swing", "fx")
    at = T0 + timedelta(days=300)
    for mode in ("structure", "ema200", "both"):
        c = build("EURUSD", frames, "swing", at, bias_mode=mode)
        assert c.layers[0].bias in (-1, 0, 1)
    s, e, b = (
        build("EURUSD", frames, "swing", at, bias_mode=m).layers[0].bias
        for m in ("structure", "ema200", "both")
    )
    assert b == (s if s == e else 0)
    assert (
        stack_for(Timeframe.M15) == "day"
        and stack_for(Timeframe.H1) == "swing"
        and stack_for(Timeframe.D1) == "swing"
    )
    one = build("EURUSD", frames, "beginner", at)
    assert len(one.layers) == 1 and one.layers[0].timeframe is Timeframe.D1


def test_summary_says_no_trade_when_the_bias_chart_has_no_direction(m15: pd.DataFrame) -> None:
    frames = resample_stack(m15, "swing", "metal")
    b = MTFBuilder("XAUUSD", frames, "swing", digits=2)
    seen = set()
    for d in range(200, 330, 3):
        c = b.context(T0 + timedelta(days=d, hours=7))
        text = c.summary()
        assert text.startswith("Gold ") and "volatility" in text
        if c.bias == 0:
            assert "No clear direction on the daily chart: no trade." in text and not c.tradeable
        elif c.entry.label not in ("trend_up", "trend_down"):
            assert "no trade for now" in text and not c.tradeable
        seen.add(c.tradeable)
    assert False in seen


def test_missing_layers_say_so() -> None:
    df = walk(400, 1)
    df["ts_close"] = df["ts_open"] + timedelta(hours=1)
    c = build("EURUSD", {Timeframe.H1: df}, "swing")
    assert c.layers[0].label == "no_data" and "not enough daily history" in c.summary()


def test_regime_study_tables_on_a_market_that_trends_then_ranges() -> None:
    from app.analysis.regime_study import regime_stats

    a = walk(1500, 1, drift=0.6)
    b = ranging(1500, 2)
    b[["open", "high", "low", "close"]] += a["close"].iloc[-1] - 1000
    lab, vol = regime_stats(pd.concat([a.drop(columns="ts_open"), b], ignore_index=True), digits=2)
    by = lab.set_index("regime")
    assert (
        by.loc["trend_up", "with_trend_atr"] > 1
        and by.loc["trend_up", "fwd_eff"] > by.loc["range", "fwd_eff"]
    )
    assert (
        set(vol["volatility"]) <= {"low", "normal", "high", "extreme"}
        and vol["n"].sum() == by.loc["all", "n"]
    )
