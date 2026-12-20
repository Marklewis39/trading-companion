"""Shock detector (T08 part C, step 11): an unscheduled, unusual move on a closed 1-minute bar.

A shock is a bar whose return is more than 4 times the recent volatility (an EWMA of 1-minute returns) AND that
shows stress in the market: the spread is more than 3 times its median, or the number of ticks is more than 3
times its median. A big move alone is not enough (thin markets drift); both together are what a surprise looks
like. Shocks spread to closely related markets (gold and silver, the US indices, bitcoin and ether, the oils).

Two additions, from replaying real MT5 history (tests/news/test_shock_live.py):
- a move of more than 10 times normal is a shock on its own: on some brokers' gold feed the payrolls jump
  (+1.4% in a minute) came with no spread or tick spike at all;
- the daily rollover (16:55–17:15 New York time) is ignored: spreads there widen 5–12x every day and the first
  prices of the new day jump, which is not news;
- "3 times the median" is measured against the busier of the last day and the last hour, so the ordinary burst
  of activity when London or New York opens (several times the quiet Asian hours) is not mistaken for news.

Bars come from the broker's history in tests and replays, and from live quotes otherwise (``M1Builder``).
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from statistics import median
from zoneinfo import ZoneInfo

from app.domain import Bar, canonical_symbol

RELATED: list[set[str]] = [
    {"XAUUSD", "XAGUSD"},
    {"US30", "NAS100", "US500"},
    {"BTCUSD", "ETHUSD", "BTC/USDT", "ETH/USDT"},
    {"USOIL", "UKOIL"},
]


NEW_YORK = ZoneInfo("America/New_York")


def in_rollover(t: datetime) -> bool:
    """16:55–17:15 New York time: the daily FX/CFD rollover (wide spreads, the new day's first prices)."""
    ny = t.astimezone(NEW_YORK)
    m = ny.hour * 60 + ny.minute
    return 16 * 60 + 55 <= m < 17 * 60 + 15


def related(symbol: str) -> set[str]:
    """Canonical names of markets that move with this one (not including itself)."""
    c = canonical_symbol(symbol)
    for g in RELATED:
        if c in g:
            return g - {c}
    return set()


@dataclass(frozen=True)
class Shock:
    symbol: str
    at: datetime  # the bar's close
    ret: float  # the bar's return (close / previous close − 1)
    z: float  # |log return| / EWMA sigma
    why: str  # "spread 4.1x normal", "ticks 5.0x normal"

    def text(self, digits_pct: int = 1) -> str:
        return (f"Unusual move in {self.symbol}: {'+' if self.ret >= 0 else '−'}{abs(self.ret):.{digits_pct + 1}%} "
                f"in 1 minute ({self.z:.0f}x normal, {self.why})")  # fmt: skip


@dataclass
class ShockDetector:
    """One per symbol. Feed closed M1 bars in order."""

    symbol: str
    z_limit: float = 4.0
    stress_multiple: float = 3.0
    extreme_z: float = 10.0  # a shock even without spread/tick stress
    halflife: int = 60  # bars: the EWMA volatility mostly reflects the last hour
    warmup: int = 120  # bars before it may fire
    median_window: int = 1440  # one day of bars for the spread and tick medians
    refractory: int = 10  # bars after a shock that do not count as a new one
    _var: float | None = None
    _prev: float | None = None
    _n: int = 0
    _since: int = 10**9
    _spreads: deque[float] = field(default_factory=lambda: deque(maxlen=1440))
    _ticks: deque[int] = field(default_factory=lambda: deque(maxlen=1440))
    _hour_spreads: deque[float] = field(default_factory=lambda: deque(maxlen=60))
    _hour_ticks: deque[int] = field(default_factory=lambda: deque(maxlen=60))
    _bars: int = 0
    _med: tuple[float, float] = (
        0.0,
        0.0,
    )  # (spread, ticks), refreshed every 15 bars (a full sort per bar is slow)

    def __post_init__(self) -> None:
        self._spreads = deque(maxlen=self.median_window)
        self._ticks = deque(maxlen=self.median_window)

    def update(self, bar: Bar) -> Shock | None:
        close = float(bar.close)
        shock = None
        self._since += 1
        if self._prev is not None and self._prev > 0 and close > 0:
            r = math.log(close / self._prev)
            if self._var is not None and self._n >= self.warmup and self._var > 0:
                z = abs(r) / math.sqrt(self._var)
                stress = self._stress(bar) if z > self.z_limit else ""
                if not stress and z > self.extreme_z:
                    stress = "a move far beyond normal"
                if (
                    z > self.z_limit
                    and stress
                    and self._since > self.refractory
                    and not in_rollover(bar.ts_open)
                ):
                    shock = Shock(self.symbol, bar.ts_close, math.expm1(r), z, stress)
                    self._since = 0
            # update after the check, so the shock bar does not hide itself
            a = 1 - 0.5 ** (1 / self.halflife)
            self._var = r * r if self._var is None else (1 - a) * self._var + a * r * r
            self._n += 1
        self._prev = close
        if bar.spread is not None:
            self._spreads.append(float(bar.spread))
            self._hour_spreads.append(float(bar.spread))
        self._ticks.append(bar.tick_volume)
        self._hour_ticks.append(bar.tick_volume)
        self._bars += 1
        if self._bars % 15 == 0 or self._bars == 30:
            self._med = (median(self._spreads) if self._spreads else 0.0, float(median(self._ticks)))
        return shock

    def _stress(self, bar: Bar) -> str:
        if bar.spread is not None and len(self._spreads) >= 30:
            med = max(self._med[0], median(self._hour_spreads))
            if med > 0 and float(bar.spread) > self.stress_multiple * med:
                return f"spread {float(bar.spread) / med:.1f}x normal"
        if len(self._ticks) >= 30:
            med_t = max(self._med[1], float(median(self._hour_ticks)))
            if med_t > 0 and bar.tick_volume > self.stress_multiple * med_t:
                return f"{bar.tick_volume / med_t:.1f}x the usual number of price changes"
        return ""


@dataclass
class M1Builder:
    """Turns live quotes into closed 1-minute bars: bid OHLC, the widest spread seen, and the tick count."""

    _open: dict[str, Bar] = field(default_factory=dict)

    def add(self, symbol: str, bid: Decimal, ask: Decimal, at: datetime) -> Bar | None:
        """Returns the previous minute's bar when a quote arrives in a new minute."""
        start = at.replace(second=0, microsecond=0)
        spread = max(ask - bid, Decimal(0))
        cur = self._open.get(symbol)
        done = None
        if cur is not None and cur.ts_open != start:
            done = cur
            cur = None
        if cur is None:
            self._open[symbol] = Bar(ts_open=start, ts_close=start + timedelta(minutes=1), open=bid, high=bid,
                                     low=bid, close=bid, tick_volume=1, spread=spread)  # fmt: skip
        else:
            self._open[symbol] = cur.model_copy(update={
                "high": max(cur.high, bid), "low": min(cur.low, bid), "close": bid,
                "tick_volume": cur.tick_volume + 1, "spread": max(cur.spread or Decimal(0), spread)})  # fmt: skip
        return done
