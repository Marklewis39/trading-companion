"""T10: market structure, SMC features and patterns on hand-built bars, plus the replay (non-repaint) and streaming
checks over random data."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from app.analysis.chart_reading import ChartReader, Settings, analyze
from app.analysis.features import EVIDENCE, Detection, Grade
from app.analysis.patterns import candles, converging, doubles, flags, head_shoulders, rsi_divergence, wyckoff
from app.analysis.structure import (
    Bars,
    angular_level,
    breaks,
    fvgs,
    inducement,
    labels,
    liquidity,
    order_blocks,
    premium_discount,
    pullback_extreme,
    round_levels,
    round_steps,
    sr_zones,
    swing_trend,
    swings,
    touch_count,
    zigzag,
)
from app.domain import Timeframe
from tests.data.helpers import make_bars

T0 = datetime(2026, 12, 7, 0, 0, tzinfo=UTC)  # a Monday


def frame(rows: list[tuple[float, float, float, float]], vol: list[float] | None = None) -> pd.DataFrame:
    n = len(rows)
    o, h, lo, c = (np.array(x, dtype=float) for x in zip(*rows, strict=True))
    return pd.DataFrame({"ts_open": [T0 + timedelta(hours=i) for i in range(n)], "open": o, "high": h, "low": lo,
                         "close": c, "tick_volume": vol if vol is not None else [100.0] * n})  # fmt: skip


def path(
    closes: list[float], wick: float = 0.2, start: float | None = None
) -> list[tuple[float, float, float, float]]:
    """Candles that open at the previous close and close at each value, with ``wick`` beyond the body."""
    rows = []
    prev = closes[0] if start is None else start
    for c in closes:
        rows.append((prev, max(prev, c) + wick, min(prev, c) - wick, c))
        prev = c
    return rows


def calm(n: int = 20, px: float = 100.0) -> list[tuple[float, float, float, float]]:
    """Quiet warm-up so ATR(14) is about 1.0: candles of range 1 around ``px``."""
    return [(px, px + 0.5, px - 0.5, px + (0.1 if i % 2 else -0.1)) for i in range(n)]


def bars(rows: list[tuple[float, float, float, float]], vol: list[float] | None = None) -> Bars:
    return Bars.from_frame(frame(rows, vol), digits=2)


def kinds(ds: list[Detection]) -> list[str]:
    return [d.kind for d in ds]


# ---------------------------------------------------------------- swings and structure


def test_swing_is_known_k_bars_after_the_extreme_and_flat_tops_count_once() -> None:
    b = bars(path([1, 2, 3, 5, 3, 2, 1, 2, 3, 3, 2, 1], wick=0))
    sw = swings(b, 2)
    highs = [s for s in sw if s.kind == "swing_high"]
    assert [(s.start, s.at, s.price) for s in highs] == [(3, 5, 5.0), (8, 10, 3.0)]  # flat top 3,3: first bar
    assert all(s.at == s.start + 2 for s in sw)
    lows = [s for s in sw if s.kind == "swing_low"]
    assert [(s.start, s.price) for s in lows] == [(6, 1.0)]


def test_zigzag_confirms_a_top_after_a_two_atr_fall_and_flags_the_last_leg() -> None:
    rows = calm(20) + path([100, 101, 102, 104, 103, 101.5, 100.5], wick=0.1, start=100)
    zz, last = zigzag(bars(rows), 2.0)
    top = next(d for d in zz if d.kind == "zigzag_high" and d.start >= 20)
    assert top.price == pytest.approx(104.1) and top.at > top.start
    assert last is not None and last.meta["provisional"] is True


def test_higher_highs_and_lows_make_an_uptrend_then_a_choch_on_the_first_close_below() -> None:
    up = [1, 3, 2, 4, 3, 5, 4, 6, 5, 7, 6, 8, 7]
    rows = path([v * 1.0 for x in up for v in (x, x)], wick=0.05)  # each value twice: swings with k=1
    b = bars(rows)
    sw = swings(b, 1)
    lab = labels(sw)
    assert {"HH", "HL"} <= set(kinds(lab)) and not {"LH", "LL"} & set(kinds(lab))
    assert swing_trend(len(b), lab)[-1] == 1
    ev = breaks(b, sw)
    assert ev and all(e.kind == "bos" and e.direction == 1 for e in ev)
    drop = path([v * 1.0 for x in up for v in (x, x)] + [6.5, 5.0, 4.0], wick=0.05)
    b2 = bars(drop)
    ev2 = breaks(b2, swings(b2, 1))
    assert ev2[-1].kind == "choch" and ev2[-1].direction == -1
    assert "trend may be turning down" in ev2[-1].text
    assert all(e.at > e.meta["swing_at"] for e in ev2)  # never breaks a swing before it is confirmed


def test_wick_mode_breaks_on_the_high_not_the_close() -> None:
    rows = [*calm(10), (100, 103, 99.5, 100.2), (100.2, 100.6, 99, 99.5), (99.5, 100, 98.9, 99.2),
                       (99.2, 103.5, 99, 100)]  # fmt: skip
    b = bars(rows)
    sw = swings(b, 1)
    assert not [e for e in breaks(b, sw, "close") if e.at == 13]
    assert [e.kind for e in breaks(b, sw, "wick") if e.at == 13] == ["bos"]


def test_pullback_extreme_trend_holds_in_the_pullback_and_flips_below_its_low() -> None:
    closes = [100, 102, 104, 103, 102, 105, 107, 106, 104.5, 103.5]
    b = bars(path(closes, wick=0.1))
    trend, phase, prot = pullback_extreme(b)
    assert trend[7] == 1 and phase[7] == -1  # pulling back, trend intact
    assert prot[6] == pytest.approx(101.9)  # low of the pullback before the new high at bar 5
    b2 = bars(path([*closes, 101.0], wick=0.1))
    t2, _, p2 = pullback_extreme(b2)
    assert t2[-1] == -1 and p2[-1] == pytest.approx(107.1)  # flipped down: now protected by the impulse high


def test_premium_discount_is_the_position_in_the_swing_range() -> None:
    b = bars(path([1, 2, 3, 5, 3, 2, 1, 2, 3, 4, 3, 2, 3], wick=0))
    pd_ = premium_discount(b, swings(b, 2))
    assert np.isnan(pd_[5]) and pd_[-1] == pytest.approx((3 - 1) / (4 - 1))  # latest high 4 (bar 9), low 1


# ---------------------------------------------------------------- SMC


def test_fair_value_gaps_midpoint_mitigation_and_size_filter() -> None:
    rows = [*calm(20), (100, 100.5, 99.5, 100.4), (100.4, 103, 100.3, 102.8), (102.8, 103.5, 101.5, 103.2),
                       (103.2, 103.4, 102.0, 102.2), (102.2, 102.4, 100.8, 101.0)]  # fmt: skip
    b = bars(rows)
    g = [x for x in fvgs(b) if x.at >= 20]
    assert len(g) == 1
    gap = g[0]
    assert (gap.direction, gap.bottom, gap.top, gap.at) == (1, 100.5, 101.5, 22)
    assert gap.meta["mid"] == pytest.approx(101.0)
    assert gap.touched_at == 24  # low 100.8 trades back into the gap
    assert gap.broken_at is None
    assert gap.as_of(23) is not None and gap.as_of(23).touched_at is None  # type: ignore[union-attr]
    assert not [x for x in fvgs(b, min_atr=5.0) if x.at >= 20]


def displacement() -> list[tuple[float, float, float, float]]:
    """Swing high at 101, a down candle, then a fast up move that leaves a gap and closes above 101."""
    return [
        *calm(20),
        (100.0, 101.0, 99.8, 100.2),  # 20: swing high 101
        (100.2, 100.4, 99.6, 99.8),
        (99.8, 100.0, 99.0, 99.2),
        (99.2, 99.4, 98.6, 98.8),  # 23: last down candle (order block)
        (98.8, 100.6, 98.7, 100.5),  # 24: closes above the block's high
        (100.5, 102.2, 100.4, 102.0),  # 25: closes above 101 -> BOS; gap 99.4..100.4 (bars 23..25)
        (102.0, 102.5, 101.6, 102.3),
        (102.3, 102.4, 99.3, 99.6),  # 27: back into the block's range -> mitigated
    ]


def test_order_block_is_the_last_down_candle_before_the_break_with_its_rules() -> None:
    b = bars(displacement())
    sw = swings(b, 2)
    brk = breaks(b, sw)
    bos = [e for e in brk if e.direction == 1 and e.at >= 20]
    assert bos and bos[0].at == 25 and bos[0].price == 101.0
    gaps = fvgs(b)
    obs = [o for o in order_blocks(b, brk, gaps, sw) if o.at == 25]
    ob = next(o for o in obs if o.meta["where"] == "extreme")
    assert ob.start == 23 and (ob.bottom, ob.top) == (98.6, 99.4)
    assert ob.meta["rule_a"] and ob.meta["rule_b"] and ob.meta["rule_d"]
    assert ob.meta["range_zone"][0] == 98.6 and ob.meta["pivot_zone"] == (98.6, 99.4)
    assert ob.touched_at == 27 and ob.fresh(26) and not ob.fresh(27)
    assert ob.meta["in_discount"] is True and ob.meta["swept_liquidity"] is False  # spec 16 zone flags
    no_gap_rule = order_blocks(b, brk, [], sw, frozenset({"a", "b"}))
    assert not [o for o in no_gap_rule if o.at == 25]  # rule (b): no gap, no block
    assert [o for o in order_blocks(b, brk, [], sw, frozenset({"a"})) if o.at == 25]  # rule switched off


def test_equal_highs_make_a_liquidity_pool_and_a_wick_through_is_a_sweep() -> None:
    rows = calm(220)
    hi = [(100, 102.0, 99.6, 100.1), (100.1, 100.3, 99.5, 99.8), (99.8, 100.2, 99.4, 99.9), (99.9, 100.3, 99.5, 100.0),
          (100, 102.05, 99.6, 100.2), (100.2, 100.4, 99.5, 99.9), (99.9, 100.3, 99.4, 99.8), (99.8, 100.2, 99.5, 100.0),
          (100, 102.6, 99.8, 101.5)]  # fmt: skip
    b = bars(rows + [(r[0], r[1], r[2], r[3]) for r in hi])
    liq = liquidity(b, swings(b, 2))
    pool = next(x for x in liq if x.kind == "liquidity" and x.direction == -1 and x.price >= 102)
    assert pool.price == 102.05 and pool.meta["touches"] == 2
    sweep = next(x for x in liq if x.kind == "sweep")
    assert sweep.at == len(b) - 1 and "stops were taken" in sweep.text


# ---------------------------------------------------------------- support / resistance


def test_support_zone_from_repeated_swing_lows_with_round_numbers_and_prior_day() -> None:
    lows = []
    for _ in range(4):
        lows += path([102, 101, 100.0, 101, 102, 103], wick=0.05)
    rows = calm(20, 102) + lows + path([103, 104, 104.5], wick=0.05)
    b = bars(rows)
    sw = swings(b, 2)
    t = len(b) - 1
    zones = sr_zones(b, sw, t, asset_class="index")
    sup = next(z for z in zones if z.kind == "support" and z.bottom <= 99.95 <= z.top)
    assert sup.touches >= 3
    assert "turned here" in sup.text
    assert any(z.kind.startswith("prior_day") for z in zones)
    assert touch_count(b, sup, t) >= 1
    assert sr_zones(b, sw, t) == sr_zones(bars(rows), swings(bars(rows), 2), t)


def test_round_number_spacing_per_market() -> None:
    assert round_steps(1.0850, "fx", 5) == pytest.approx((0.005, 0.01))
    assert round_steps(157.3, "fx", 3) == pytest.approx((0.5, 1.0))
    assert round_steps(2412.0, "metal", 2) == (10.0, 50.0)
    assert 1.09 in round_levels(1.0873, 0.005, 0.005)


def test_angular_support_through_rising_swing_low_closes() -> None:
    b = bars(path([5, 4, 3, 4, 5, 6, 5, 4, 5, 6, 7, 8, 7, 6], wick=0))
    lvl = angular_level(b, swings(b, 2), len(b) - 1)
    assert lvl is not None and lvl[0] == "support"


# ---------------------------------------------------------------- candles


def candle_case(extra: list[tuple[float, float, float, float]]) -> list[Detection]:
    b = bars(calm(20) + extra)
    return [d for d in candles(b, []) if d.at >= 20]


@pytest.mark.parametrize(
    ("rows", "kind", "direction"),
    [
        ([(100, 100.3, 99.3, 99.4), (99.3, 100.6, 99.2, 100.5)], "engulfing", 1),
        (
            [(100, 100.3, 99.3, 99.4), (99.6, 100.6, 99.5, 100.5)],
            "engulfing_fx",
            1,
        ),  # gap up: FX variant only
        ([(100, 100.1, 98.0, 99.95)], "pin_bar", 1),
        ([(99.0, 101.0, 98.9, 99.05)], "pin_bar", -1),
        ([(100, 100.4, 99.0, 100.3)], "candle_382", 1),
        ([(100, 100.6, 99.4, 100.02)], "doji", 0),
        ([(100, 100.8, 99.2, 100.5), (100.4, 100.6, 99.5, 100.1)], "inside_bar", 0),
        ([(101, 101.1, 99.4, 99.5), (99.7, 100.2, 99.6, 100.0)], "harami", 1),
        (
            [(101, 101.1, 99.9, 100.0), (99.9, 100.0, 99.6, 99.8), (99.8, 100.9, 99.7, 100.8)],
            "morning_star",
            1,
        ),
        (
            [(100, 101.1, 99.9, 101.0), (101.0, 101.3, 100.9, 101.1), (101.1, 101.2, 100.1, 100.2)],
            "evening_star",
            -1,
        ),
        (
            [(100, 100.7, 99.95, 100.6), (100.6, 101.3, 100.5, 101.2), (101.2, 101.9, 101.1, 101.8)],
            "three_soldiers",
            1,
        ),
        ([(100, 100.05, 99.3, 99.4), (99.4, 99.5, 98.7, 98.8), (98.8, 98.9, 98.1, 98.2)], "three_crows", -1),
        ([(100, 101.2, 100.0, 101.15)], "marubozu", 1),
        ([(100, 100.4, 99.6, 100.1), (100.1, 100.8, 100.0, 100.7)], "close_beyond", 1),
    ],
)
def test_candle_patterns(rows: list[tuple[float, float, float, float]], kind: str, direction: int) -> None:
    found = [d for d in candle_case(rows) if d.kind == kind and d.at == 20 + len(rows) - 1]
    assert found, kinds(candle_case(rows))
    assert found[0].direction == direction
    assert found[0].meta["context"] and found[0].text


def test_classic_engulfing_needs_the_body_covered_but_the_fx_variant_does_not() -> None:
    got = kinds(candle_case([(100, 100.3, 99.3, 99.4), (99.6, 100.6, 99.5, 100.5)]))
    assert "engulfing_fx" in got and "engulfing" not in got


def test_hammer_name_depends_on_context() -> None:
    rows = (
        calm(20)
        + path([99.5, 99, 98.5, 98, 97.5, 97, 96.5, 96, 95.5, 95], wick=0.1, start=100)
        + [(95, 95.1, 93.0, 94.95)]
    )
    d = next(x for x in candles(bars(rows), []) if x.kind == "pin_bar" and x.at == len(rows) - 1)
    assert d.meta["context"] == "after a fall" and d.text.startswith("Hammer")


# ---------------------------------------------------------------- chart patterns


def test_double_top_with_neckline_targets_and_termination_rule() -> None:
    up = [100 + 0.5 * i for i in range(10)]  # to 104.5
    first = [105, 104, 103, 102.5, 102, 102.5, 103, 103.5, 104, 104.5, 105.05, 104.5, 103.5, 102.5, 101.5]
    rows = calm(20) + path(up + first, wick=0.1, start=100)
    b = bars(rows)
    sw = swings(b, 2)
    dt = [d for d in doubles(b, sw) if d.kind == "double_top"]
    assert dt, kinds(sw)
    d = dt[0]
    assert d.meta["neckline"] == pytest.approx(101.9)
    assert d.meta["first_target"] == pytest.approx(d.meta["neckline"] - 0.7 * d.meta["height"])
    assert d.meta["termination_rule"] is True and d.meta["retest"] == d.meta["neckline"]
    assert b.c[d.at] < d.meta["neckline"] and all(b.c[20 + 10 : d.at] >= d.meta["neckline"])


def test_head_and_shoulders_confirms_on_a_close_through_the_neckline() -> None:
    seq = [
        100,
        101,
        102,
        103,
        102,
        101,
        102,
        103,
        104,
        105,
        104,
        103,
        102,
        101,
        102,
        103,
        102.9,
        102,
        101,
        100,
        99.5,
    ]
    rows = calm(20) + path([float(x) for x in seq], wick=0.05, start=100)
    b = bars(rows)
    hs = head_shoulders(b, swings(b, 2))
    assert [d.kind for d in hs] == ["head_shoulders"]
    assert hs[0].direction == -1 and hs[0].meta["first_target"] < hs[0].meta["neckline"]


def test_ascending_triangle_breakout_up() -> None:
    seq = [100, 101, 102, 103, 102, 101, 100, 101, 102, 103, 102.2, 101.5, 101, 101.5, 102, 103, 102.5, 102, 101.7,
           102.2, 102.6, 103, 102.8, 102.4, 102.6, 103.0, 103.6, 104.2]  # fmt: skip
    rows = calm(20) + path([float(x) for x in seq], wick=0.05, start=100)
    b = bars(rows)
    tri = converging(b, swings(b, 2), n=2)
    assert tri and tri[-1].direction == 1 and tri[-1].meta["retest"] == tri[-1].price


def test_bull_flag_after_a_sharp_pole() -> None:
    pole = [100 + 0.9 * i for i in range(1, 7)]  # +5.4 in 6 bars
    flag = [105.0, 104.6, 104.2, 104.4, 104.0]
    rows = calm(20) + path([*pole, *flag, 105.8], wick=0.1, start=100)
    fl = flags(bars(rows))
    assert fl and fl[-1].direction == 1 and fl[-1].at == len(rows) - 1
    assert fl[-1].meta["target"] > fl[-1].meta["first_target"] > fl[-1].price


def test_wyckoff_spring_needs_volume() -> None:
    rows = [*calm(45), (99.6, 99.7, 98.8, 99.7)]
    vol = [100.0] * 45 + [300.0]
    assert [d.kind for d in wyckoff(bars(rows, vol))] == ["spring"]
    assert wyckoff(bars(rows, [100.0] * 46)) == []


def test_rsi_bearish_divergence() -> None:
    seq = [100 + i for i in range(15)] + [113, 112, 111, 112, 113, 114.2, 115, 114, 113, 112]
    rows = calm(20) + path([float(x) for x in seq], wick=0.05, start=100)
    b = bars(rows)
    div = rsi_divergence(b, swings(b, 2))
    assert div and div[-1].direction == -1 and "RSI" in div[-1].text


# ---------------------------------------------------------------- whole analysis: no repainting, streaming, text


def random_frame(n: int, seed: int) -> pd.DataFrame:
    s = datetime(2026, 1, 5, tzinfo=UTC)
    return make_bars(s, s + timedelta(hours=n), Timeframe.H1, seed=seed, vol=0.004).reset_index(drop=True)


def key(d: Detection) -> tuple[object, ...]:
    return (d.at, d.kind, d.start, d.direction, round(d.price, 9), d.touched_at, d.broken_at)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_replay_no_detector_repaints(seed: int) -> None:
    df = random_frame(700, seed)
    full = analyze(df, digits=5)
    assert len({d.kind for d in full.detections}) >= 20  # the check covers most detectors
    for t in range(60, len(df), 37):
        part = analyze(df.iloc[: t + 1].reset_index(drop=True), digits=5)
        want = sorted(key(d) for d in full.as_of(t))
        got = sorted(key(d) for d in part.detections)
        assert got == want, f"bar {t}: {set(got) ^ set(want)}"
        assert part.zones(t) == full.zones(t)
        for arr in ("trend", "phase", "swing_trend"):
            assert np.array_equal(getattr(part, arr), getattr(full, arr)[: t + 1])


def test_streaming_reader_matches_batch() -> None:
    df = random_frame(260, 4)
    reader = ChartReader(window=1000, digits=5)
    seen = []
    for row in df.to_dict("records"):
        seen += reader.update(row)
    batch = analyze(df, digits=5)
    assert sorted(key(d) for d in seen) == sorted(key(d.as_of(d.at)) for d in batch.detections)  # type: ignore[union-attr]


def test_every_detection_is_explained_and_graded() -> None:
    a = analyze(random_frame(700, 5), digits=5, settings=Settings(asset_class="fx"))
    assert a.detections
    for d in a.detections:
        assert d.kind in EVIDENCE, d.kind
        assert d.text and d.grade in set(Grade)
    assert EVIDENCE["engulfing"].grade is Grade.WEAK and EVIDENCE["fvg"].grade is Grade.EXPERIMENTAL
    assert a.summary() and all(isinstance(x, str) and x for x in a.summary())
    objs = a.chart_objects()
    assert set(objs) == {"boxes", "lines", "labels"}
    for z in a.overlay_zones():
        assert z["from"] <= z["to"] and z["kind"]


def test_fvgs_match_the_smartmoneyconcepts_formula() -> None:
    """Reference: smartmoneyconcepts 0.0.27 ``smc.fvg`` (index = middle candle, middle candle in the gap's direction,
    mitigated by the first later low <= top / high >= bottom). Ours reports the gap one bar later, at the close of
    the third candle (the library's index needs the next bar: lookahead when used live). On 3000 random H1 bars the
    real library gave 1527 gaps, all identical to ours including the mitigation bar (checked 2026-12-15)."""
    df = random_frame(1500, 9)
    o, h, lo, c = df["open"], df["high"], df["low"], df["close"]
    bull = (h.shift(1) < lo.shift(-1)) & (c > o)
    bear = (lo.shift(1) > h.shift(-1)) & (c < o)
    ref = []
    for i in np.flatnonzero((bull | bear).to_numpy()):
        up = bool(bull.iloc[i])
        top = lo.iloc[i + 1] if up else lo.iloc[i - 1]
        bottom = h.iloc[i - 1] if up else h.iloc[i + 1]
        later = (lo.iloc[i + 2 :] <= top) if up else (h.iloc[i + 2 :] >= bottom)
        mit = int(np.argmax(later.to_numpy())) + i + 2 if later.any() else None
        ref.append((i + 1, 1 if up else -1, top, bottom, mit))
    b = Bars.from_frame(df, 5)
    ours = [(g.at, g.direction, g.top, g.bottom, g.touched_at) for g in fvgs(b)
            if (b.c[g.at - 1] > b.o[g.at - 1]) == (g.direction > 0) and b.c[g.at - 1] != b.o[g.at - 1]]  # fmt: skip
    assert ours == ref


def test_pattern_study_on_a_random_walk_finds_no_edge() -> None:
    """On random data no pattern should look like an edge: almost every |z| stays below 3."""
    from app.analysis.study import HORIZONS, forward_stats, report

    a = analyze(random_frame(3000, 8), digits=5)
    df = forward_stats(a)
    assert {"kind", "direction", "grade", "n", *(f"z_{h}" for h in HORIZONS)} <= set(df.columns)
    zs = df[[f"z_{h}" for h in HORIZONS]].to_numpy(dtype=float)
    zs = zs[np.isfinite(zs)]
    assert zs.size > 30 and float(np.mean(np.abs(zs) < 3)) > 0.95
    text = report({"RANDOM": df}, "H1", T0, T0)
    assert "## RANDOM" in text and "| kind |" in text


def test_pattern_study_finds_a_planted_edge_with_the_right_sign() -> None:
    """After every big up candle, price drifts up for 5 bars: bullish marubozu must show a clearly positive edge."""
    from app.analysis.study import forward_stats

    rng = np.random.default_rng(3)
    n = 8000
    noise = rng.normal(0, 1.0, n)
    steps = noise.copy()
    for i in range(n - 6):
        if noise[i] > 2.0:  # triggers from the original noise, so the plant cannot cascade
            steps[i + 1 : i + 6] += 1.5  # planted follow-through
    close = 1000 + np.cumsum(steps)
    open_ = np.r_[close[0], close[:-1]]
    rows = [(o, max(o, c) + 0.05, min(o, c) - 0.05, c) for o, c in zip(open_, close, strict=True)]
    df = frame(rows)
    df["ts_open"] = [T0 + timedelta(hours=i) for i in range(n)]
    st = forward_stats(analyze(df, digits=2))
    row = st[(st.kind == "marubozu") & (st.direction == "bullish")].iloc[0]
    assert row["edge_5"] > 0.1 and row["z_5"] > 3  # diluted: most big candles qualify, ~1 in 12 is planted


def test_inducement_is_the_first_minor_low_of_the_pullback_above_the_zone() -> None:
    rows = [
        *displacement()[:27],
        (102.3, 102.4, 101.5, 101.7),  # 27
        (101.7, 101.8, 101.0, 101.3),  # 28: minor swing low 101.0, above the block (98.6-99.4)
        (101.3, 102.0, 101.2, 101.9),
        (101.9, 102.6, 101.8, 102.4),  # 30: the swing low is confirmed here
        (102.4, 102.5, 99.2, 99.5),  # 31: price reaches the block
    ]
    b = bars(rows)
    sw = swings(b, 2)
    brk = breaks(b, sw)
    obs = order_blocks(b, brk, fvgs(b), sw)
    (idm,) = [d for d in inducement(b, obs, swings(b, 2)) if d.meta["zone_at"] == 25]
    assert (idm.start, idm.at, idm.price, idm.direction) == (28, 30, 101.0, 1)
    assert "stops may be taken first" in idm.text


def test_flip_zones_follow_their_definition_on_random_data() -> None:
    """Hand-building a supply failure, a CHoCH and a higher low is long; check every flip zone found in random data
    meets the definition instead."""
    found = 0
    for seed in (1, 2, 3, 6):
        a = analyze(random_frame(1500, seed), digits=5)
        obs = a.of("order_block")
        for f in a.of("flip_zone"):
            found += 1
            zone = next(o for o in obs if o.at == f.meta["zone_at"] and o.start == f.start)
            assert zone.meta["break"] == "choch" and zone.direction == f.direction
            assert any(o.direction == -f.direction and o.broken_at is not None and zone.start <= o.broken_at <= zone.at
                       for o in obs)  # fmt: skip
            want = "swing_low" if f.direction > 0 else "swing_high"
            conf = next(s for s in a.swing_list if s.kind == want and s.at == f.at)
            assert conf.price > f.top if f.direction > 0 else conf.price < f.bottom  # type: ignore[operator]
    assert found > 0
