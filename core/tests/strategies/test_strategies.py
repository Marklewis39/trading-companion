"""T12: strategy framework, library rules, ensemble, approval gate."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from app.analysis.features import Detection, Zone
from app.analysis.mtf import resample_stack
from app.domain import AutonomyLevel, Side, Timeframe
from app.news.events import EconomicEvent, Impact, Tier
from app.risk import TradeRequest
from app.strategies import (
    REGISTRY,
    STRATEGIES,
    TEMPLATES,
    Features,
    Signal,
    Status,
    StatusStore,
    catalog,
    combine,
    compile_plan,
    evaluate,
    run,
)
from app.strategies.library.institutional import LateDayMomentum, MultiSpeedTrend
from app.strategies.library.intraday import OpeningRangeBreakout, OpeningRangeGap
from app.strategies.library.news import PostReleaseContinuation, PostReleaseFade, PreFomcDrift
from app.strategies.library.price_action import BreakoutRetest, CandleAtLevel, PullbackContinuation
from app.strategies.library.reversion import BollingerReversion, ConnorsRsi2, WeakClose
from app.strategies.library.smc import FiveBoxPlan, IctSetup
from app.strategies.library.trend import (
    CarryTilt,
    CryptoTrend,
    MaPullback,
    TimeSeriesMomentum,
    TurtleBreakout,
)
from tests.data.helpers import make_bars

T0 = datetime(2024, 1, 1, tzinfo=UTC)
Row = tuple[float, float, float, float]


def frame(rows: list[Row], tf: Timeframe = Timeframe.D1, start: datetime = T0) -> pd.DataFrame:
    o, h, lo, c = (list(x) for x in zip(*rows, strict=True))
    return pd.DataFrame({"ts_open": [start + i * tf.delta for i in range(len(rows))],
                         "open": o, "high": h, "low": lo, "close": c, "tick_volume": 100})  # fmt: skip


def flat(n: int, mid: float = 100.0, amp: float = 1.0) -> list[Row]:
    return [(mid, mid + amp, mid - amp, mid + (0.2 * amp if i % 2 else -0.2 * amp)) for i in range(n)]


def trend(n: int, start: float, step: float, amp: float = 0.3) -> list[Row]:
    out = []
    for i in range(n):
        c = start + step * (i + 1)
        o = c - step
        out.append((o, max(o, c) + amp, min(o, c) - amp, c))
    return out


def feats(rows: list[Row], tf: Timeframe = Timeframe.D1, **kw: Any) -> Features:
    kw.setdefault("digits", 2)
    return Features(kw.pop("symbol", "XAUUSD"), tf.value, frame(rows, tf, kw.pop("start", T0)), **kw)


def entries(res: Any) -> list[Signal]:
    return [s for s in res.signals if s.kind == "entry"]


def inject(f: Features, *, kinds: dict[str, list[Detection]] | None = None, n: int | None = None,
           premium: float = 0.3, trend_: int = 1, phase: int = 1, protected: float = float("nan"),
           swing_list: list[Detection] | None = None) -> None:  # fmt: skip
    """Replace T10's chart reading with hand-made detections so a rule can be tested on its own."""
    n = n or f.n
    f.__dict__["analysis"] = SimpleNamespace(
        premium=np.full(n, premium), trend=np.full(n, trend_), phase=np.full(n, phase),
        protected=np.full(n, protected), swing_list=swing_list or [], detections=[],
    )  # fmt: skip
    f.__dict__["by_kind"] = kinds or {}


# ---------------------------------------------------------------- framework


@pytest.mark.parametrize("cls", STRATEGIES, ids=lambda c: c.id)
def test_every_strategy_declares_itself_and_has_a_card(cls: Any) -> None:
    info = cls.info()
    assert info["grade"] in ("strong", "moderate", "experimental") and cls.name and cls.description
    assert cls.timeframes and cls.suitable_regimes and cls.expectation and cls.family
    card = next(c for c in catalog() if c["id"] == cls.id)["card"]
    for heading in (
        "## What it does",
        "## When it works",
        "## When it fails",
        "## Evidence",
        "## What to expect",
    ):
        assert heading in card
    assert next(c for c in catalog() if c["id"] == cls.id)["status"] == (
        "control" if cls.kind == "control" else "paper"
    )


def test_parameters_are_checked_against_their_ranges() -> None:
    assert TurtleBreakout(system=1).lens == (20, 10)
    with pytest.raises(ValueError, match="one of"):
        TurtleBreakout(system=3)
    with pytest.raises(ValueError, match="between"):
        TurtleBreakout(stop_atr=9.0)
    with pytest.raises(ValueError, match="unknown"):
        TurtleBreakout(colour="red")


@pytest.fixture(scope="module")
def datasets() -> dict[str, tuple[pd.DataFrame, str, str, Timeframe]]:
    d1 = make_bars(T0, T0 + timedelta(days=900), Timeframe.D1, seed=5, vol=0.012)
    m15 = make_bars(T0, T0 + timedelta(days=40), Timeframe.M15, seed=4, vol=0.003)
    h1 = make_bars(T0, T0 + timedelta(days=120), Timeframe.H1, seed=6, vol=0.004)
    return {"d1": (d1, "US30", "index", Timeframe.D1), "m15": (m15, "EURUSD", "fx", Timeframe.M15),
            "h1": (h1, "EURUSD", "fx", Timeframe.H1)}  # fmt: skip


def _features(df: pd.DataFrame, sym: str, ac: str, tf: Timeframe) -> Features:
    higher = (
        {}
        if tf is Timeframe.D1
        else {k: v for k, v in resample_stack(df, "swing", ac).items() if k is not tf}
    )
    return Features(sym, tf.value, df, digits=5 if ac == "fx" else 2, asset_class=ac, higher=higher)


def _applicable() -> list[tuple[Any, str]]:
    out = []
    for cls in STRATEGIES:
        for key, tf in (("d1", "D1"), ("m15", "M15"), ("h1", "H1")):
            if tf in cls.timeframes and cls.kind != "filter":
                out.append((cls, key))
                break
    return out


@pytest.mark.parametrize(("cls", "key"), _applicable(), ids=lambda x: getattr(x, "id", x))
def test_strategies_are_deterministic_and_never_look_ahead(
    cls: Any, key: str, datasets: dict[str, Any]
) -> None:
    """Acceptance: same input, same signals. Signals made on data up to bar T equal the full run's signals up to T."""
    df, sym, ac, tf = datasets[key]
    full = run(cls(), _features(df, sym, ac, tf), gate_regime=False)
    again = run(cls(), _features(df, sym, ac, tf), gate_regime=False)
    assert [s.model_dump() for s in full.signals] == [s.model_dump() for s in again.signals]
    n = len(df)
    at = sorted({s.at for s in full.signals})
    picks = (
        [at[int(i * (len(at) - 1) / 2)] for i in range(3)] if at else []
    )  # a leak shows where signals fire
    for cut in sorted({*picks, int(n * 0.85)}):
        part_df = df.iloc[: cut + 1]
        part = run(cls(), _features(part_df, sym, ac, tf), gate_regime=False)
        want = [s.model_dump() for s in full.signals if s.at <= cut]
        assert [s.model_dump() for s in part.signals] == want
    for s in full.signals:
        assert s.rationale and 0 <= s.confidence <= 1 and s.timeframe == tf.value


def test_regime_gate_skips_entries_the_strategy_does_not_suit() -> None:
    rows = flat(260, 100, 1.0)
    rows += [(100, 100.2, 97.5, 97.6)]  # close below the lower band
    rows += [(97.6, 99.8, 97.5, 99.5)]  # back inside
    f = feats(rows)
    gated, free = run(BollingerReversion(), f), run(BollingerReversion(), f, gate_regime=False)
    assert len(entries(free)) >= len(entries(gated))
    assert gated.skipped_regime + len(entries(gated)) >= len(entries(free))


# ---------------------------------------------------------------- S1-S7


def test_s1_turtle_buys_a_55_bar_breakout_with_a_2n_stop_and_exits_on_the_opposite_channel() -> None:
    rows = [*flat(80), (100.5, 103.5, 100.3, 103.2)]
    rows += [*trend(15, 103.2, 0.5), (110.6, 110.7, 108.9, 109.0)]  # a dip that stays above the 20-bar low
    rows += [(109.0, 109.1, 104.0, 104.5)]  # close below the 20-bar low of the run, still above the stop
    res = run(TurtleBreakout(system=2), feats(rows))
    (e,) = entries(res)
    n = float(feats(rows).ind("atr", 20)[80])
    assert (e.at, e.side) == (80, "buy") and e.stop == pytest.approx(103.2 - 2 * n)
    assert "55-bar high" in e.rationale[0]
    assert not entries(run(TurtleBreakout(), feats([*flat(80), (100, 100.9, 99.5, 100.6)])))


def test_s1_system_1_skips_a_breakout_after_a_winner() -> None:
    rows = [*flat(60), (100.5, 101.6, 100.3, 101.5), *trend(12, 101.5, 0.6)]
    rows += [(108.7, 108.8, 101.9, 102.0)]  # closes below the 10-bar low, above the stop: exit, a winner
    rows += [*flat(25, 106, 0.6), (106, 109.5, 105.9, 109.3)]  # next 20-bar breakout
    res = run(TurtleBreakout(system=1), feats(rows))
    assert len(entries(res)) == 1 and res.trades[0].win is True
    assert len(entries(run(TurtleBreakout(system=1, skip_after_win=False), feats(rows)))) == 2


def test_s2_momentum_follows_the_year_and_flips_with_an_exit() -> None:
    up = trend(300, 100, 0.2, 0.5)
    down = trend(300, up[-1][3], -0.3, 0.5)
    res = run(TimeSeriesMomentum(), feats(up + down))
    sides = [(s.kind, s.side) for s in res.signals]
    assert sides[0] == ("entry", "buy") and sides[-1] == ("entry", "sell")
    f = feats(up + down)
    for s in res.signals:  # only at the weekly review (first bar of a new week)
        assert f.close_time[s.at].isocalendar()[:2] != f.close_time[s.at - 1].isocalendar()[:2]


def test_s3_buys_the_first_strong_close_after_a_dip_into_the_ema_zone() -> None:
    rows = trend(260, 100, 0.5)
    last = rows[-1][3]
    rows += [(last, last + 0.2, last - 3.0, last - 2.8), (last - 2.8, last - 2.6, last - 5.5, last - 5.2)]
    rows += [(last - 5.2, last - 1.0, last - 5.4, last - 1.2)]  # strong close back above the 20 EMA
    f = feats(rows)
    res = run(MaPullback(), f, gate_regime=False)
    (e,) = entries(res)
    assert e.at == len(rows) - 1 and e.side == "buy" and e.stop is not None
    assert e.targets[0] == pytest.approx(e.entry + 2 * (e.entry - e.stop))
    assert not entries(run(MaPullback(), feats(trend(270, 100, 0.5)), gate_regime=False))


def test_s4_connors_buys_a_two_day_dip_above_the_200_day_and_sells_above_the_5_day() -> None:
    rows = trend(230, 100, 0.3, 0.6)
    c = rows[-1][3]
    rows += [
        (c, c + 0.1, c - 2.2, c - 2.0),
        (c - 2.0, c - 1.9, c - 4.3, c - 4.0),
        (c - 4.0, c - 3.9, c - 6.2, c - 6.0),
    ]
    rows += [(c - 6.0, c + 0.5, c - 6.1, c + 0.4)]
    res = run(ConnorsRsi2(), feats(rows, asset_class="index", symbol="US30"), gate_regime=False)
    assert [(s.kind, s.side) for s in res.signals][:2] == [("entry", "buy"), ("exit", "sell")]
    down = trend(230, 200, -0.3, 0.6)
    d = down[-1][3]
    down += [(d, d + 0.1, d - 2.2, d - 2.0), (d - 2.0, d - 1.9, d - 4.3, d - 4.0)]
    assert not entries(run(ConnorsRsi2(), feats(down, asset_class="index"), gate_regime=False))


def test_s16_owns_an_index_only_while_it_closes_near_the_low_of_the_day() -> None:
    weak, middle = (100, 101, 99, 99.1), (100, 101, 99, 100)
    no_range = (100.0, 100.0, 100.0, 100.0)
    rows = [*[middle] * 30, weak, weak, middle, no_range, middle]
    res = run(WeakClose(), feats(rows, asset_class="index", symbol="US100"))
    assert [(s.kind, s.at) for s in res.signals] == [("entry", 30), ("exit", 32)]
    (e,) = entries(res)
    assert e.side == "buy" and e.stop is not None and 3.5 < e.entry - e.stop < 4.5  # 2 ATR of about 2
    assert not WeakClose().applies("fx", "D1") and not WeakClose().applies("index", "H1")


def test_s5_bollinger_buys_the_close_back_inside_and_targets_the_middle_band() -> None:
    rows = [*flat(260, 100, 0.5), (100, 100.1, 97.0, 97.2), (97.2, 99.6, 97.1, 99.5)]
    (e,) = entries(run(BollingerReversion(), feats(rows), gate_regime=False))
    mid = float(feats(rows).ind("bollinger", 20, 2.0, key="mid")[-1])
    assert e.side == "buy" and e.targets == [pytest.approx(mid)] and e.stop < 97.0  # type: ignore[operator]


def test_s6_opening_range_breakout_once_a_day_and_out_before_the_close() -> None:
    start = datetime(2026, 1, 13, 8, 0, tzinfo=UTC)  # 09:30 New York = 14:30 UTC in winter
    rows: list[Row] = []
    for i in range(52):  # 08:00 .. 21:00 UTC, 15-minute bars
        t = start + timedelta(minutes=15 * i)
        if t == datetime(2026, 1, 13, 14, 30, tzinfo=UTC):
            rows.append((100, 101, 99, 100.2))  # the opening range
        elif t == datetime(2026, 1, 13, 15, 0, tzinfo=UTC):
            rows.append((100.2, 101.8, 100.1, 101.6))  # first close above the range
        elif t == datetime(2026, 1, 13, 16, 0, tzinfo=UTC):
            rows.append((100.5, 102.5, 100.4, 102.2))  # a second break: ignored
        else:
            rows.append((100.4, 100.7, 100.1, 100.4))
    f = feats(rows, Timeframe.M15, start=start, asset_class="index", symbol="US30")
    res = run(OpeningRangeBreakout(), f)
    (e,) = entries(res)
    assert e.side == "buy" and e.stop == 99 and e.time == datetime(2026, 1, 13, 15, 15, tzinfo=UTC)
    (x,) = [s for s in res.signals if s.kind == "exit"]
    assert x.time == datetime(2026, 1, 13, 21, 0, tzinfo=UTC)
    assert e.time and OpeningRangeBreakout().close_by(e.time) == x.time, "the MT5 trade guard relies on it"


@pytest.mark.parametrize("sign", [1, -1])
def test_s6b_needs_a_gap_and_a_second_close_outside_the_range(sign: int) -> None:
    start = datetime(2026, 1, 13, 14, 30, tzinfo=UTC)  # 09:30 New York

    def day(*after: Row) -> list[Row]:
        rows = [(100, 101, 99, 100)] * 3 + [(100, 100.8, 99.8, 100.5), *after]
        rows += [(rows[-1][3],) * 4] * 3
        rows = [(100, 100.5, 99.5, 100)] * 30 + rows
        return rows if sign > 0 else [(200 - o, 200 - lo, 200 - h, 200 - c) for o, h, lo, c in rows]

    def go(*after: Row) -> list[Signal]:
        f = feats(
            day(*after), Timeframe.M5, start=start - timedelta(minutes=150), asset_class="index", symbol="NAS"
        )
        return entries(run(OpeningRangeGap(), f))

    breakout = (100.5, 102.0, 100.4, 101.9)
    (e,) = go(breakout, (101.9, 102.6, 101.5, 102.4))
    assert e.side == ("buy" if sign > 0 else "sell")
    assert (e.stop - 100) * sign == pytest.approx(0.4)  # type: ignore[operator]  # behind the breakout candle
    assert (e.targets[0] - e.entry) * sign == pytest.approx(2 * 2.0)  # twice the risk
    assert not go(
        breakout, (101.9, 102.6, 100.7, 102.4)
    )  # no gap: it dipped into the candle before the breakout
    assert not go(breakout, (101.9, 102.0, 100.85, 100.9))  # closed back inside the range


def test_s7_carry_nudges_confidence_toward_the_side_that_earns_swap() -> None:
    s = Signal(strategy_id="x", strategy_name="X", symbol="AUDJPY", timeframe="D1", side="buy", at=1, entry=1.0,
               stop=0.9, confidence=0.5)  # fmt: skip
    up = CarryTilt().adjust(s, (2.5, -6.0))
    down = CarryTilt().adjust(s.model_copy(update={"side": "sell", "stop": 1.1}), (2.5, -6.0))
    assert up.confidence == pytest.approx(0.6) and "earns swap" in up.rationale[-1]
    assert down.confidence == pytest.approx(0.4) and "costs swap" in down.rationale[-1]
    assert CarryTilt().adjust(s, None) is s


# ---------------------------------------------------------------- S8-S12 (hand-made T10 detections)


def london_m15(n: int, mid: float = 1.1000, amp: float = 0.0006) -> tuple[list[Row], datetime]:
    end = datetime(2026, 1, 13, 8, 0, tzinfo=UTC)  # last bar 08:00-08:15 UTC: London kill zone
    return flat(n, mid, amp), end - (n - 1) * Timeframe.M15.delta


def det(kind: str, d: int, at: int, price: float, **kw: Any) -> Detection:
    return Detection(kind, d, at, kw.pop("start", at - 3), price, kw.pop("text", f"{kind} at {price}"), **kw)


def test_s8_ict_needs_sweep_then_choch_then_a_fresh_zone_in_discount() -> None:
    rows, start = london_m15(300)
    rows[280] = (1.1000, 1.1004, 1.0985, 1.1001)  # the sweep candle
    rows[-1] = (1.1008, 1.1014, 1.1006, 1.1010)
    kinds = {"sweep": [det("sweep", 1, 280, 1.0990)], "choch": [det("choch", 1, 290, 1.1005)],
             "fvg": [det("fvg", 1, 292, 1.09975, top=1.1000, bottom=1.0995)],
             "liquidity": [det("liquidity", -1, 200, 1.1060)]}  # fmt: skip
    f = feats(rows, Timeframe.M15, start=start, digits=5, symbol="EURUSD")
    inject(f, kinds=kinds)
    (e,) = entries(run(IctSetup(), f, start=299, gate_regime=False))
    assert (e.side, e.order_type, e.entry, e.targets) == ("buy", "limit", 1.1000, [1.1060])
    assert e.stop is not None and e.stop < 1.0985 and any("sweep" in r.lower() for r in e.rationale)
    (early,) = entries(run(IctSetup(target_front_run=0.5), f, start=299, gate_regime=False))
    assert 1.1000 < early.targets[0] < 1.1060 and "early" in (early.exit_plan or "")
    fp = feats(rows, Timeframe.M15, start=start, digits=5, symbol="EURUSD")
    inject(fp, kinds={**kinds, "liquidity": [*kinds["liquidity"], det("liquidity", 1, 250, 1.0994)]})
    assert entries(run(IctSetup(), fp, start=299, gate_regime=False))  # off by default
    assert not entries(
        run(IctSetup(avoid_pool_within=3.0), fp, start=299, gate_regime=False)
    )  # equal lows below
    assert not entries(
        run(IctSetup(zone_swept="require"), f, start=299, gate_regime=False)
    )  # FVG took no stops
    deep = det("order_block", 1, 285, 1.09895, top=1.0992, bottom=1.0987, meta={"swept_liquidity": False})
    fz = feats(rows, Timeframe.M15, start=start, digits=5, symbol="EURUSD")
    inject(fz, kinds={**kinds, "order_block": [deep]})
    (far,) = entries(run(IctSetup(zone_swept="extreme"), fz, start=299, gate_regime=False))
    assert (
        far.entry == 1.0992
        and far.stop is not None
        and far.stop < 1.0985
        and "furthest" in " ".join(far.rationale)
    )
    assert entries(run(IctSetup(), fz, start=299, gate_regime=False))[0].entry == 1.1000  # off by default
    ok = det("order_block", 1, 292, 1.09975, top=1.1000, bottom=1.0995, meta={"swept_liquidity": True})
    fs = feats(rows, Timeframe.M15, start=start, digits=5, symbol="EURUSD")
    inject(fs, kinds={**{k: v for k, v in kinds.items() if k != "fvg"}, "order_block": [deep, ok]})
    for m in ("require", "extreme"):  # the newest zone took stops: trade it
        assert entries(run(IctSetup(zone_swept=m), fs, start=299, gate_regime=False))[0].entry == 1.1000
    mid = run(IctSetup(entry_mode="midpoint"), f, start=299, gate_regime=False)
    assert entries(mid)[0].entry == pytest.approx(1.09975)
    f2 = feats(rows, Timeframe.M15, start=start, digits=5, symbol="EURUSD")
    inject(f2, kinds={k: v for k, v in kinds.items() if k != "sweep"})
    assert not entries(run(IctSetup(), f2, start=299, gate_regime=False))
    assert entries(run(IctSetup(require_sweep=False), f2, start=299, gate_regime=False))
    f3 = feats(
        rows, Timeframe.M15, start=start + timedelta(hours=5), digits=5, symbol="EURUSD"
    )  # 13:00: NY zone
    inject(f3, kinds=kinds, premium=0.7)  # premium: no buy
    assert not entries(run(IctSetup(), f3, start=299, gate_regime=False))


def test_s9_candle_at_a_well_tested_support_with_the_trend() -> None:
    rows = trend(260, 100, 0.3)
    f = feats(rows)
    t = f.n - 1
    lo = rows[-1][2]
    candle = det("engulfing", 1, t, rows[-1][3], text="Bullish engulfing candle")
    inject(f, kinds={"engulfing": [candle]})
    f._ind[("_zones", t, 8)] = [
        Zone("support", lo - 0.2, lo + 0.3, 1.0, 3, "Support: price turned here 3 times")
    ]
    (e,) = entries(run(CandleAtLevel(), f, start=t, gate_regime=False))
    assert e.side == "buy" and e.stop == pytest.approx(lo - 0.1 * f.bars.atr_at(t))
    assert e.targets[0] == pytest.approx(e.entry + 2 * (e.entry - e.stop))  # type: ignore[operator]
    f._ind[("_zones", t, 8)] = [Zone("support", lo - 0.2, lo + 0.3, 1.0, 2, "Support: 2 times")]
    assert not entries(run(CandleAtLevel(), f, start=t, gate_regime=False))


def test_s10_pullback_continuation_places_a_buy_stop_above_the_trigger_candle() -> None:
    rows = trend(130, 84, 0.2)  # ... to 110 by bar 129
    rows += [(110, 110.2, 107.5, 107.8), (107.8, 108.0, 104.0, 104.3), (104.3, 104.5, 100.0, 100.8)]
    rows += [(100.8, 105.0, 100.6, 104.8)]  # closes above the previous high: the trigger
    f = feats(rows)
    t = f.n - 1
    high = det("swing_high", 1, 131, 110.2, start=129)
    inject(f, trend_=1, phase=-1, protected=84.0, swing_list=[high])
    (e,) = entries(run(PullbackContinuation(), f, start=t, gate_regime=False))
    assert (
        (e.side, e.order_type) == ("buy", "stop")
        and e.entry > 105.0
        and e.stop is not None
        and e.stop < 100.0
    )
    assert e.targets == [pytest.approx(110.0)] and e.meta["depth"] == pytest.approx(
        (110.2 - 100.0) / 26.2, abs=0.01
    )
    inject(f, trend_=1, phase=1, protected=84.0, swing_list=[high])
    assert not entries(run(PullbackContinuation(), f, start=t, gate_regime=False))


def test_s11_buys_the_retest_of_a_broken_triangle_line() -> None:
    rows = [*flat(150, 99, 0.4), (99.2, 101.2, 99.1, 101.0)]  # breakout bar 150 through the line at 100
    rows += [(101.0, 101.1, 100.4, 100.6), (100.6, 100.7, 100.05, 100.3), (100.3, 101.3, 100.2, 101.2)]
    f = feats(rows)
    inject(f, kinds={"triangle": [det("triangle", 1, 150, 100.0, start=120, text="Triangle breakout up")]})
    (e,) = entries(run(BreakoutRetest(), f, start=151, gate_regime=False))
    assert e.at == f.n - 1 and e.side == "buy" and e.stop == pytest.approx(100.05 - f.bars.atr_at(e.at))
    assert "break-even" in e.exit_plan


def test_s12_five_box_limit_at_the_zone_edge_with_a_3r_target() -> None:
    rows, start = london_m15(300)
    rows[-1] = (1.1018, 1.1022, 1.1015, 1.1020)
    ob = det("order_block", 1, 230, 1.1000, top=1.1005, bottom=1.0995,
             meta={"swept_liquidity": True, "range_zone": (1.0995, 1.1005), "pivot_zone": (1.0997, 1.1003)})  # fmt: skip
    kinds = {"bos": [det("bos", 1, 250, 1.1050)], "order_block": [ob]}
    f = feats(rows, Timeframe.M15, start=start, digits=5, symbol="EURUSD", asset_class="fx")
    inject(f, kinds=kinds)
    (e,) = entries(run(FiveBoxPlan(), f, start=299, gate_regime=False))
    assert (e.entry, e.order_type) == (1.1005, "limit") and e.stop == pytest.approx(1.0993)
    assert e.targets[0] == pytest.approx(1.1005 + 3 * 0.0012)
    g = feats(rows, Timeframe.M15, start=start, digits=5, symbol="GBPJPY", asset_class="fx")
    inject(g, kinds=kinds)
    assert not entries(run(FiveBoxPlan(), g, start=299, gate_regime=False))


# ---------------------------------------------------------------- news


def nfp(z: float, at: datetime) -> EconomicEvent:
    return EconomicEvent(source="test", value_id=f"nfp-{z}", event_id="nfp", time_utc=at, country="US",
                         currency="USD", title="Non-Farm Payrolls", impact=Impact.HIGH, tier=Tier.ONE,
                         actual=250, forecast=180, z_surprise=z)  # fmt: skip


def news_bars(spike: Row, after: Row) -> tuple[list[Row], datetime, datetime]:
    start = datetime(2026, 1, 9, 1, 0, tzinfo=UTC)
    release = datetime(2026, 1, 9, 13, 30, tzinfo=UTC)
    rows = []
    for i in range(70):
        t = start + i * Timeframe.M15.delta
        rows.append(spike if t == release else after if t == release + Timeframe.M15.delta else
                    (1.1000, 1.1010, 1.0990, 1.1000))  # fmt: skip
    return rows, start, release


def test_n1_follows_a_big_surprise_after_the_first_15_minutes() -> None:
    rows, start, rel = news_bars((1.1000, 1.1010, 1.0980, 1.0985), (1.0985, 1.0990, 1.0970, 1.0975))
    f = feats(rows, Timeframe.M15, start=start, digits=5, symbol="EURUSD", events=[nfp(2.0, rel)])
    (e,) = entries(run(PostReleaseContinuation(), f))
    assert e.side == "sell" and e.time == rel + 2 * Timeframe.M15.delta and e.stop == 1.1010
    assert PostReleaseContinuation().close_by(e.time) == datetime(2026, 1, 9, 21, 0, tzinfo=UTC)
    evening = datetime(2026, 1, 9, 23, 0, tzinfo=UTC)
    assert PostReleaseContinuation().close_by(evening) == evening, "after the session end it leaves at once"
    small = feats(rows, Timeframe.M15, start=start, digits=5, symbol="EURUSD", events=[nfp(0.4, rel)])
    assert not entries(run(PostReleaseContinuation(), small))


def test_n2_fades_a_big_jump_on_an_unsurprising_number() -> None:
    rows, start, rel = news_bars((1.1000, 1.1070, 1.0995, 1.1060), (1.1060, 1.1062, 1.1035, 1.1040))
    f = feats(rows, Timeframe.M15, start=start, digits=5, symbol="EURUSD", events=[nfp(0.1, rel)])
    (e,) = entries(run(PostReleaseFade(), f))
    assert e.side == "sell" and e.targets == [1.1000] and e.stop == 1.1070


def test_n3_pre_fomc_control_buys_the_close_before_and_sells_at_two() -> None:
    start = datetime(2026, 1, 24, 0, 0, tzinfo=UTC)
    rows = flat(120, 40000, 30)
    fomc = EconomicEvent(source="test", value_id="fomc", event_id="fomc", time_utc=datetime(2026, 1, 28, 19, 0, tzinfo=UTC),
                         country="US", currency="USD", title="Fed Interest Rate Decision", impact=Impact.HIGH,
                         tier=Tier.ONE)  # fmt: skip
    f = feats(rows, Timeframe.H1, start=start, symbol="US30", asset_class="index", events=[fomc])
    res = run(PreFomcDrift(), f)
    assert [(s.kind, s.time) for s in res.signals] == [
        ("entry", datetime(2026, 1, 27, 21, 0, tzinfo=UTC)), ("exit", datetime(2026, 1, 28, 19, 0, tzinfo=UTC))]  # fmt: skip
    assert PreFomcDrift.kind == "control"


# ---------------------------------------------------------------- ensemble


def sig(name: str, side: str, conf: float, family: str, grade: str = "moderate") -> Signal:
    return Signal(strategy_id=name, strategy_name=name, symbol="EURUSD", timeframe="H1", side=side, at=10,
                  entry=1.1, stop=1.09 if side == "buy" else 1.11, confidence=conf, family=family, grade=grade)  # fmt: skip


def test_ensemble_says_no_trade_when_confident_strategies_disagree() -> None:
    r = combine([sig("A", "buy", 0.7, "trend"), sig("B", "sell", 0.6, "reversion")])
    assert r.verdict == "no_trade" and r.side is None and "disagree" in r.reason
    weak = combine([sig("A", "buy", 0.7, "trend"), sig("B", "sell", 0.3, "reversion")])
    assert weak.verdict == "trade" and weak.side == "buy" and weak.against
    assert combine([]).verdict == "none" and combine([]).p_win is None


def test_agreement_raises_confidence_but_one_family_counts_once() -> None:
    one = combine([sig("A", "buy", 0.6, "trend")]).confidence
    two_families = combine([sig("A", "buy", 0.6, "trend"), sig("B", "buy", 0.6, "smc")]).confidence
    same_family = combine([sig("A", "buy", 0.6, "trend"), sig("B", "buy", 0.6, "trend")]).confidence
    assert two_families > one == same_family


# ---------------------------------------------------------------- approval gate


def test_only_the_validation_lab_can_approve(tmp_path: Path) -> None:
    st = StatusStore(tmp_path / "s.json", managed=REGISTRY)
    with pytest.raises(PermissionError):
        st.set("s1_turtle", Status.APPROVED, by="user")
    st.set("s1_turtle", Status.APPROVED, by="validation_lab")
    assert StatusStore(tmp_path / "s.json").live_allowed("s1_turtle")
    assert st.governs("user:my_plan") and not st.governs(None) and not st.governs("manual")


async def test_unapproved_strategies_cannot_send_beyond_paper(tmp_path: Path) -> None:
    """Acceptance: an unapproved strategy's order goes to paper even when the account allows more."""
    from tests.execution.test_execution import broker, engine

    e = await engine(tmp_path, AutonomyLevel.APPROVE, live=broker())
    e.strategy_status = StatusStore(managed=REGISTRY)
    req = TradeRequest(symbol="EURUSD", side=Side.BUY, stop=Decimal("1.07800"), target=Decimal("1.08400"),
                       strategy_id="s1_turtle")  # fmt: skip
    o = await e.submit(req)
    assert o.paper and any("not approved" in w for w in o.warnings)
    e.strategy_status.set("s1_turtle", Status.APPROVED, by="validation_lab")
    o2 = await e.submit(req)
    assert not o2.paper  # approved: the account's own mode (approve) applies
    manual = await e.submit(TradeRequest(symbol="EURUSD", side=Side.BUY, stop=Decimal("1.07800")))
    assert not manual.paper


# ---------------------------------------------------------------- plan builder, evaluate


def test_trading_plans_compile_and_bad_plans_say_why() -> None:
    for t in TEMPLATES:
        assert compile_plan(t).id.startswith("user:")
    with pytest.raises(ValueError, match="at least one condition"):
        compile_plan({"name": "x", "entry": []})
    with pytest.raises(ValueError, match="Unknown entry condition"):
        compile_plan({"name": "x", "entry": [{"if": "moon_phase"}]})
    with pytest.raises(ValueError, match="at most 2%"):
        compile_plan({"name": "x", "entry": [{"if": "rsi_below"}], "risk": {"risk_pct": 5}})


def test_a_user_plan_fires_like_a_strategy() -> None:
    plan = compile_plan(TEMPLATES[0])  # close above EMA200 + RSI(2) below 10
    rows = trend(230, 100, 0.3, 0.6)
    c = rows[-1][3]
    rows += [(c, c + 0.1, c - 2.2, c - 2.0), (c - 2.0, c - 1.9, c - 4.3, c - 4.0)]
    (e,) = entries(run(plan, feats(rows), gate_regime=False))
    assert e.strategy_id == "user:trend_dip_buyer" and len(e.rationale) == 2 and e.targets


def test_evaluate_runs_only_strategies_that_suit_the_market(datasets: dict[str, Any]) -> None:
    df, sym, ac, tf = datasets["d1"]
    sigs, rec = evaluate(_features(df, sym, ac, tf), within=400)
    assert sigs and {s.strategy_id for s in sigs} <= {c.id for c in STRATEGIES if "D1" in c.timeframes}
    assert "s6_orb" not in {s.strategy_id for s in sigs} and "n3_pre_fomc" not in {
        s.strategy_id for s in sigs
    }
    assert rec.verdict in ("trade", "no_trade")


# ---------------------------------------------------------------- institutional (S13, S14)


def test_s13_follows_a_trend_both_ways_and_leaves_when_it_fades() -> None:
    res = run(MultiSpeedTrend(), feats([*flat(300), *trend(60, 100, 0.8), *trend(120, 148, -0.8)]))
    got = entries(res)
    assert (
        got[0].side == "buy" and got[0].at >= 300 and got[0].stop is not None and got[0].stop < got[0].entry
    )
    assert got[-1].side == "sell"
    assert (
        any(s.kind == "exit" and got[0].at < s.at <= got[-1].at for s in res.signals)
        or res.trades[0].reason == "stop"
    )
    assert entries(run(MultiSpeedTrend(), feats(flat(400)))) == []  # no trend, no trade


def test_s13_reads_markets_on_one_scale() -> None:
    rows = [*flat(300), *trend(60, 100, 0.8)]
    big = [(o * 10, h * 10, lo * 10, c * 10) for o, h, lo, c in rows]
    assert [s.at for s in entries(run(MultiSpeedTrend(), feats(rows)))] == [
        s.at for s in entries(run(MultiSpeedTrend(), feats(big)))
    ]


def test_s15_holds_a_coin_only_while_it_is_above_four_weeks_ago() -> None:
    rows = [*flat(60), *trend(40, 100, 1.0), *trend(60, 140, -1.0)]
    res = run(CryptoTrend(), feats(rows, asset_class="crypto_spot", symbol="BTC/USDT"))
    got = entries(res)
    assert got and all(s.side == "buy" and s.stop is not None and s.stop < s.entry for s in got)
    exits = [s for s in res.signals if s.kind == "exit"]
    assert exits or res.trades[-1].reason == "stop"
    last = max(s.at for s in got)
    assert last < 100 + 28  # nothing bought once the fall has outlasted the look-back
    assert not CryptoTrend().applies("fx", "D1")


def test_s15_stop_stays_inside_the_accounts_ten_percent_limit() -> None:
    wild = [*flat(60, amp=8.0), *trend(40, 100, 2.0)]
    got = entries(run(CryptoTrend(), feats(wild, asset_class="crypto_spot", symbol="BTC/USDT")))
    assert got
    for s in got:
        assert s.stop is not None and s.entry is not None and 0.08 < 1 - s.stop / s.entry <= 0.0901


def index_days(last_move: float) -> Features:
    """Eight winter weekdays of 30-minute bars; the price steps up at 15:00 New York each day. UTC = NY + 5."""
    start = datetime(2024, 1, 8, tzinfo=UTC)  # Monday
    rows, mid = [], 100.0
    for i in range(12 * 48):
        at = start + timedelta(minutes=30 * i)
        day = (at - start).days
        step = (
            (last_move if day == 11 else 1.0)
            if (at.hour, at.minute) == (19, 30) and at.weekday() < 5
            else 0.0
        )
        rows.append((mid, mid + max(step, 0) + 0.1, mid + min(step, 0) - 0.1, mid + step))
        mid += step
    return feats(rows, Timeframe.M30, start=start, symbol="US500", asset_class="index")


@pytest.mark.parametrize(("move", "side"), [(2.0, "buy"), (-2.0, "sell"), (0.1, None)])
def test_s14_trades_the_last_half_hour_with_the_days_move(move: float, side: str | None) -> None:
    res = run(LateDayMomentum(), index_days(move), gate_regime=False)
    day = datetime(2024, 1, 19, tzinfo=UTC)
    last = [s for s in res.signals if s.time is not None and s.time >= day]
    if side is None:
        assert last == []
        return
    assert [(s.kind, s.time) for s in last] == [("entry", day + timedelta(hours=20, minutes=30)),
                                                ("exit", day + timedelta(hours=21))]  # fmt: skip
    assert last[0].side == side
    assert last[0].time and LateDayMomentum().close_by(last[0].time) == last[1].time
