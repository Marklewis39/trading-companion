"""What a strategy may look at: ``Features`` (computed once per series) seen through ``StrategyContext`` at bar t.

Everything precomputed here is causal (indicators, T10 detections read with ``as_of``, T11 regimes, higher
timeframes read from their last closed bar). The context cuts every array at ``t``, so a strategy cannot peek ahead
even by mistake, and economic releases only show their actual numbers once their time has passed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cached_property
from typing import Any

import numpy as np
import pandas as pd

from app.analysis.chart_reading import Analysis, analyze
from app.analysis.chart_reading import Settings as ChartSettings
from app.analysis.features import Detection, Zone
from app.analysis.indicators import functions as fn
from app.analysis.mtf import MTFBuilder, MTFContext, stack_for
from app.analysis.regime import RegimeSeries, classify
from app.analysis.structure.base import Bars
from app.analysis.structure.levels import sr_zones
from app.data.frames import normalize
from app.domain import Timeframe
from app.news.events import EconomicEvent

Arr = np.ndarray[Any, np.dtype[np.float64]]


@dataclass
class Features:
    symbol: str
    timeframe: str
    df: pd.DataFrame
    digits: int = 5
    asset_class: str | None = None
    events: list[EconomicEvent] = field(default_factory=list)
    higher: dict[Timeframe, pd.DataFrame] = field(default_factory=dict)  # complete higher-timeframe bars
    swap: tuple[float, float] | None = (
        None  # (long, short) swap per lot per night, sign = paid (-) or earned (+)
    )
    _ind: dict[tuple[Any, ...], Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        tf = Timeframe(self.timeframe)
        if "ts_close" not in self.df:
            self.df = self.df.assign(ts_close=pd.to_datetime(self.df["ts_open"], utc=True) + tf.delta)
        self.df = normalize(self.df).reset_index(drop=True)
        self.bars = Bars.from_frame(self.df, self.digits)
        self.n = len(self.df)
        self.close_time = pd.DatetimeIndex(self.df["ts_open"] + pd.Timedelta(seconds=tf.seconds))
        self._close_ns = self.close_time.as_unit("ns").asi8
        self.events = sorted(self.events, key=lambda e: e.time_utc)

    @cached_property
    def analysis(self) -> Analysis:
        return analyze(self.bars, settings=ChartSettings(asset_class=self.asset_class))

    @cached_property
    def regime(self) -> RegimeSeries:
        return classify(self.bars)

    @cached_property
    def by_kind(self) -> dict[str, list[Detection]]:
        out: dict[str, list[Detection]] = {}
        for d in self.analysis.detections:
            out.setdefault(d.kind, []).append(d)
        return out

    @cached_property
    def mtf_builder(self) -> MTFBuilder | None:
        if not self.higher:
            return None
        stack = stack_for(Timeframe(self.timeframe))
        frames = dict(self.higher) | {Timeframe(self.timeframe): self.df}
        return MTFBuilder(self.symbol, frames, stack, digits=self.digits, asset_class=self.asset_class)

    def ind(self, name: str, *args: Any, key: str | None = None) -> Arr:
        """Indicator from ``indicators.functions`` on this series, cached. Dict outputs need ``key``."""
        k = (name, args, key)
        if k not in self._ind:
            b = self.bars
            f = getattr(fn, name)
            if name in ("atr", "dmi", "stochastic", "williams_r", "donchian", "keltner"):
                r = f(b.h, b.l, *args) if name == "donchian" else f(b.h, b.l, b.c, *args)
            else:
                r = f(b.c, *args)
            self._ind[k] = r[key] if key is not None else r
        out: Arr = self._ind[k]
        return out

    def htf_index(self, tf: Timeframe, t: int) -> int:
        """Index of the last ``tf`` bar closed by the close of bar t (-1 if none)."""
        df = self.higher.get(tf)
        if df is None or df.empty:
            return -1
        key = ("_htf_close", tf)
        if key not in self._ind:
            h = normalize(df)
            h = h[h["complete"]].reset_index(drop=True)
            self._ind[key] = pd.DatetimeIndex(h["ts_close"]).as_unit("ns").asi8
            self._ind[("_htf_close_px", tf)] = h["close"].to_numpy(dtype=float)
        return int(np.searchsorted(self._ind[key], self._close_ns[t], side="right")) - 1

    def htf_close(self, tf: Timeframe) -> Arr:
        out: Arr = self._ind[("_htf_close_px", tf)]
        return out


class StrategyContext:
    """Bar t of ``Features`` as one strategy sees it."""

    def __init__(
        self, f: Features, t: int, state: dict[str, Any], trade: Any = None, last: Any = None
    ) -> None:
        self.f, self.t, self.state, self.trade, self.last_trade = f, t, state, trade, last
        b = f.bars
        self.o, self.h, self.l, self.c = b.o[: t + 1], b.h[: t + 1], b.l[: t + 1], b.c[: t + 1]
        self.v = b.v[: t + 1]

    # prices ---------------------------------------------------------------

    @property
    def close(self) -> float:
        return float(self.c[-1])

    @property
    def time(self) -> datetime:
        out: datetime = self.f.close_time[self.t].to_pydatetime()
        return out

    @property
    def open_time(self) -> datetime:
        return self.time - timedelta(seconds=Timeframe(self.f.timeframe).seconds)

    @property
    def atr(self) -> float:
        return float(self.f.bars.atr_at(self.t))

    @property
    def point(self) -> float:
        return float(10.0**-self.f.digits)

    @property
    def pip(self) -> float:
        """10 points for 5/3-digit FX quotes, else one point."""
        return self.point * (10 if self.f.digits in (3, 5) else 1)

    def ind(self, name: str, *args: Any, key: str | None = None) -> Arr:
        return self.f.ind(name, *args, key=key)[: self.t + 1]

    def highest(self, n: int, *, skip: int = 0) -> float:
        """Highest high of the n bars before the last ``skip`` bars (skip=1: excluding this bar)."""
        end = self.t + 1 - skip
        return float(np.max(self.f.bars.h[max(0, end - n) : end]))

    def lowest(self, n: int, *, skip: int = 0) -> float:
        end = self.t + 1 - skip
        return float(np.min(self.f.bars.l[max(0, end - n) : end]))

    # structure (T10) --------------------------------------------------------

    def detections(self, *kinds: str, within: int | None = None) -> list[Detection]:
        """Detections of these kinds known at t (confirmed by t), as they looked at t."""
        out = []
        for k in kinds:
            for d in self.f.by_kind.get(k, ()):
                if d.at > self.t:
                    break
                if within is not None and d.at < self.t - within:
                    continue
                x = d.as_of(self.t)
                if x is not None:
                    out.append(x)
        return sorted(out, key=lambda d: (d.at, d.kind))

    def zones(self, max_zones: int = 8) -> list[Zone]:
        key = ("_zones", self.t, max_zones)
        cache = self.f._ind
        if key not in cache:
            a = self.f.analysis
            cache[key] = sr_zones(self.f.bars, a.swing_list, self.t, asset_class=self.f.asset_class,
                                  max_zones=max_zones)  # fmt: skip
        out: list[Zone] = cache[key]
        return out

    @property
    def trend(self) -> int:
        """Pullback-extreme trend (+1/-1) from T10 structure."""
        return int(self.f.analysis.trend[self.t])

    @property
    def phase(self) -> int:
        return int(self.f.analysis.phase[self.t])

    @property
    def premium(self) -> float:
        return float(self.f.analysis.premium[self.t])

    # regime / multi-timeframe (T11) ---------------------------------------------

    @property
    def regime(self) -> RegimeSeries:
        return self.f.regime

    @property
    def regime_label(self) -> str:
        return self.f.regime.label(self.t)

    def mtf(self) -> MTFContext | None:
        b = self.f.mtf_builder
        return None if b is None else b.context(self.time)

    def htf_bias(self) -> int:
        """Bias of the top higher timeframe (0 = none or no higher data): trend direction if trending, else 0."""
        b = self.f.mtf_builder
        return 0 if b is None else b.top_bias(self.time)

    # news (T08) -------------------------------------------------------------

    def released(self, since: timedelta) -> list[EconomicEvent]:
        """Releases from the last ``since`` whose numbers are out by this bar's close."""
        now = self.time
        return [e for e in self.f.events if now - since <= e.time_utc <= now]

    def scheduled(self, ahead: timedelta) -> list[EconomicEvent]:
        """Releases due within ``ahead``: time and title only, their numbers are not known yet."""
        now = self.time
        return [e.model_copy(update={"actual": None, "surprise": None, "z_surprise": None, "revised_previous": None})
                for e in self.f.events if now < e.time_utc <= now + ahead]  # fmt: skip
