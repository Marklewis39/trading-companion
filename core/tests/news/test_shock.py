"""T08 part C: the shock detector on synthetic 1-minute markets (a real NFP replay is in test_shock_live.py)."""

from __future__ import annotations

import math
import random
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.domain import Bar
from app.news.shock import M1Builder, ShockDetector, related

T0 = datetime(2026, 11, 2, tzinfo=UTC)


def calm_market(days: int, seed: int, price: float = 2400.0, start: datetime = T0) -> list[Bar]:
    """Realistic-ish quiet minutes: volatility clustering (GARCH-like), fat tails, busier London/New York hours,
    wide spreads and few ticks at the daily rollover."""
    rng = random.Random(seed)
    out = []
    var = 1e-8
    p = price
    for i in range(days * 1440):
        t = start + timedelta(minutes=i)
        h = t.hour
        season = 1.6 if 7 <= h < 17 else 0.8 if h in (21, 22) else 1.0
        var = 0.02 * 2.5e-8 + 0.08 * var * rng.gauss(0, 1) ** 2 + 0.90 * var  # GARCH(1,1)
        sigma = math.sqrt(var) * season
        z = rng.gauss(0, 1) / math.sqrt(rng.gammavariate(2.5, 1 / 2.5))  # Student-t-like tails (df≈5)
        r = sigma * z
        p *= math.exp(r)
        ticks = max(1, int(rng.gauss(40, 8) * season * (1 + 0.3 * abs(z))))  # busier when it moves, modestly
        spread = 0.25 * (4.0 if h == 21 and t.minute < 30 else 1.0) * rng.uniform(0.9, 1.2)
        q = Decimal(str(round(p, 2)))
        out.append(Bar(ts_open=t, ts_close=t + timedelta(minutes=1), open=q, high=q, low=q, close=q,
                       tick_volume=ticks, spread=Decimal(str(round(spread, 2)))))  # fmt: skip
    return out


def test_fires_on_the_release_bar_of_a_payrolls_style_jump() -> None:
    bars = calm_market(2, seed=3)
    release = T0 + timedelta(days=1, hours=13, minutes=30)
    i = next(k for k, b in enumerate(bars) if b.ts_open == release)
    b = bars[i]
    jump = b.close * Decimal("1.006")  # gold +0.6% in a minute, spread x5, ticks x6
    bars[i] = b.model_copy(update={"close": jump, "high": jump, "tick_volume": b.tick_volume * 6,
                                   "spread": (b.spread or Decimal(0)) * 5})  # fmt: skip
    for k in range(i + 1, len(bars)):
        c = bars[k].close * Decimal("1.006")
        bars[k] = bars[k].model_copy(update={"open": c, "high": c, "low": c, "close": c})
    det = ShockDetector("XAUUSD")
    fired = [s for s in (det.update(x) for x in bars) if s is not None]
    near = [s for s in fired if abs((s.at - bars[i].ts_close).total_seconds()) <= 60]  # within one bar
    assert near, "no shock on the release bar"
    assert near[0].ret > 0.005 and "normal" in near[0].why
    assert re.match(r"Unusual move in XAUUSD: \+0\.\d\d% in 1 minute \(\d+x normal, ", near[0].text())


def test_a_big_move_without_market_stress_is_not_a_shock_unless_extreme() -> None:
    bars = calm_market(1, seed=5)
    i = 900
    det = ShockDetector("XAUUSD")
    assert not [s for s in (det.update(x) for x in bars[:i]) if s is not None]
    assert det._var is not None
    sigma = math.sqrt(det._var)
    for k, fires in (
        (6, False),
        (14, True),
    ):  # 6x normal with ordinary spread and ticks: not news; 14x: a shock
        d2 = ShockDetector("XAUUSD")
        for x in bars[:i]:
            d2.update(x)
        c = bars[i - 1].close * Decimal(str(math.exp(k * sigma)))
        bar = bars[i].model_copy(update={"close": c, "tick_volume": 40, "spread": Decimal("0.25")})
        assert (d2.update(bar) is not None) is fires, k


def test_the_daily_rollover_is_ignored() -> None:
    bars = calm_market(2, seed=8)
    roll = datetime(2026, 11, 3, 22, 0, tzinfo=UTC)  # 17:00 New York (winter time)
    i = next(k for k, b in enumerate(bars) if b.ts_open == roll)
    c = bars[i].close * Decimal("1.004")
    bars[i] = bars[i].model_copy(update={"close": c, "spread": Decimal("3.0")})
    det = ShockDetector("XAUUSD")
    assert not [
        s
        for s in (det.update(x) for x in bars[: i + 1])
        if s is not None and s.at == roll + timedelta(minutes=1)
    ]


def test_fewer_than_one_false_alarm_per_day_on_30_calm_days() -> None:
    for seed, sym in ((11, "XAUUSD"), (12, "EURUSD"), (13, "US30")):
        det = ShockDetector(sym)
        alarms = sum(1 for b in calm_market(30, seed) if det.update(b) is not None)
        assert alarms / 30 < 1, (sym, alarms)


def test_quotes_become_one_minute_bars() -> None:
    m = M1Builder()
    t = datetime(2026, 12, 16, 10, 0, 5, tzinfo=UTC)
    assert m.add("EURUSD", Decimal("1.1000"), Decimal("1.1001"), t) is None
    m.add("EURUSD", Decimal("1.1005"), Decimal("1.1008"), t + timedelta(seconds=20))
    m.add("EURUSD", Decimal("1.0998"), Decimal("1.0999"), t + timedelta(seconds=40))
    bar = m.add("EURUSD", Decimal("1.1001"), Decimal("1.1002"), t + timedelta(seconds=60))
    assert bar is not None and bar.ts_open == t.replace(second=0)
    assert (bar.open, bar.high, bar.low, bar.close) == (Decimal("1.1000"), Decimal("1.1005"), Decimal("1.0998"),
                                                          Decimal("1.0998"))  # fmt: skip
    assert bar.tick_volume == 3 and bar.spread == Decimal("0.0003")


def test_shocks_spread_to_related_markets() -> None:
    assert related("XAUUSD.m") == {"XAGUSD"} and "NAS100" in related("US30") and related("EURUSD") == set()
