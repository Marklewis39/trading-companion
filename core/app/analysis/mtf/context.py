"""Multi-timeframe context (T11): what the higher timeframes say, read only from their last CLOSED bar.

A stack is bias -> setup -> entry (Elder triple screen, factor about 4-6). For each layer the regime (trend / range /
unclear), direction, volatility and bias are taken from the newest higher-timeframe bar that had closed by the
moment asked about (the same rule as ``app.data.resample.align_mtf``), so a context is identical whether it is
built from all history at once or bar by bar.

Daily bars: FX, metals and CFDs close at 17:00 New York (``ny_close``), crypto at 00:00 UTC. Bars fetched from the
broker already follow the broker's day; ``resample_stack`` uses the right anchor when building them from finer bars.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

import numpy as np
import pandas as pd

from app.analysis.features import Zone, fmt
from app.analysis.indicators.functions import ema
from app.analysis.regime.classifier import RegimeSeries, RegimeSettings, classify
from app.analysis.structure.base import Bars
from app.analysis.structure.levels import sr_zones
from app.analysis.structure.swings import swings
from app.analysis.structure.trend import breaks
from app.data.frames import normalize
from app.data.resample import Anchor, resample
from app.domain import Timeframe

TF = Timeframe
STACKS: dict[str, tuple[Timeframe, ...]] = {
    "position": (TF.W1, TF.D1, TF.H4),
    "swing": (TF.D1, TF.H4, TF.H1),  # default
    "day": (TF.H4, TF.H1, TF.M15),
    "scalp": (TF.H1, TF.M15, TF.M5),  # advanced only
    # presets from the course review
    "day_course": (TF.H4, TF.H1, TF.M30, TF.M15),
    "smc": (TF.H4, TF.M15, TF.M1),
    "beginner": (TF.D1,),
}
BiasMode = Literal["structure", "ema200", "both"]
TF_WORDS = {TF.W1: "weekly", TF.D1: "daily", TF.H4: "4-hour", TF.H1: "1-hour", TF.M30: "30-minute",
            TF.M15: "15-minute", TF.M5: "5-minute", TF.M1: "1-minute"}  # fmt: skip
NAMES = {"XAU": "Gold", "XAG": "Silver", "BTC": "Bitcoin", "ETH": "Ether", "US30": "The Dow (US30)",
         "NAS100": "The Nasdaq 100", "US500": "The S&P 500", "SPX500": "The S&P 500"}  # fmt: skip
LEVEL_KINDS = (
    "support",
    "resistance",
    "prior_day_high",
    "prior_day_low",
    "prior_week_high",
    "prior_week_low",
)


def stack_for(entry: Timeframe) -> str:
    """The preset whose entry timeframe is ``entry`` (swing when none matches)."""
    for name in ("swing", "day", "scalp", "position"):
        if STACKS[name][-1] is entry:
            return name
    return "swing"


def display_name(symbol: str) -> str:
    s = symbol.upper().replace(".", "")
    for k, v in NAMES.items():
        if s.startswith(k):
            return v
    return symbol


@dataclass(frozen=True)
class Layer:
    timeframe: Timeframe
    role: str  # "bias", "setup" or "entry"
    bar_close: datetime | None  # close time of the bar this layer was read from (None: no closed bar yet)
    label: str  # trend_up / trend_down / range / unclear / chaotic / no_data
    direction: int
    bias: int  # +1 / -1 / 0 under the chosen bias mode
    phase: int  # +1 moving with the trend, -1 pulling back
    volatility: str
    volatile_trend: bool
    zones: tuple[Zone, ...] = ()

    @property
    def words(self) -> str:
        return TF_WORDS.get(self.timeframe, self.timeframe.value)


@dataclass(frozen=True)
class MTFContext:
    symbol: str
    stack: str
    layers: tuple[Layer, ...]
    price: float
    atr: float  # entry timeframe ATR(14)
    digits: int
    ltf_shift_confirmed: bool  # entry-timeframe structure has broken in the bias direction
    support: Zone | None = None  # nearest higher-timeframe level below the price
    resistance: Zone | None = None  # nearest higher-timeframe level above
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def bias(self) -> int:
        """Direction to trade in: the bias chart's bias, but only while that chart is trending."""
        top = self.layers[0]
        return top.bias if top.label in ("trend_up", "trend_down") else 0

    @property
    def entry(self) -> Layer:
        return self.layers[-1]

    @property
    def aligned(self) -> bool:
        """Every layer with a direction points the bias way."""
        return self.bias != 0 and all(x.bias in (0, self.bias) for x in self.layers)

    @property
    def dist_support_atr(self) -> float | None:
        return None if self.support is None or not self.atr else (self.price - self.support.top) / self.atr

    @property
    def dist_resistance_atr(self) -> float | None:
        return (
            None
            if self.resistance is None or not self.atr
            else (self.resistance.bottom - self.price) / self.atr
        )

    @property
    def tradeable(self) -> bool:
        """A direction on the bias chart and no chop on the entry chart. Choppy / undecided = no trade."""
        return self.bias != 0 and (len(self.layers) == 1 or self.entry.label in ("trend_up", "trend_down"))

    def summary(self) -> str:
        """One or two plain sentences, e.g. "Gold is in a strong uptrend on the daily chart, pulling back on the
        4-hour, volatility high." """
        name = display_name(self.symbol)
        top = self.layers[0]
        parts = [f"{name} {_describe(top, None)} on the {top.words} chart"]
        ref = top if self.bias else None
        for x in self.layers[1:]:
            parts.append(f"{_describe(x, ref, lower=True)} on the {x.words}")
        text = ", ".join(parts) + f", volatility {self.entry.volatility}."
        way = {1: "up", -1: "down"}.get(self.bias)
        if top.label == "no_data":
            return f"{name}: not enough {top.words} history to read the bigger picture yet."
        if way is None:
            return text + f" No clear direction on the {top.words} chart: no trade."
        if len(self.layers) > 1 and self.entry.label not in ("trend_up", "trend_down"):
            return text + f" Choppy and undecided on the {self.entry.words}: no trade for now."
        if len(self.layers) > 1:
            if self.ltf_shift_confirmed:
                text += f" The {self.entry.words} structure has turned {way}, in line with the {top.words}."
            else:
                text += f" Wait for the {self.entry.words} structure to turn {way} before entering."
        return text

    def levels_text(self) -> list[str]:
        out = []
        for z, side, d in ((self.support, "below", self.dist_support_atr),
                           (self.resistance, "above", self.dist_resistance_atr)):  # fmt: skip
            if z is not None and d is not None:
                out.append(f"{z.text} ({d:.1f} ATR {side})")
        return out


def _a(word: str) -> str:
    return ("an " if word[0] in "aeiou" else "a ") + word


def _describe(x: Layer, ref: Layer | None, *, lower: bool = False) -> str:
    """How one layer reads; lower layers are described relative to a trending bias layer (``ref``)."""
    if x.label == "no_data":
        return "no data"
    if x.label in ("trend_up", "trend_down"):
        if ref is not None:
            if x.direction != ref.bias:
                return "moving against it"
            return "pulling back" if x.phase < 0 else "moving with it"
        way = "uptrend" if x.direction > 0 else "downtrend"
        if x.phase < 0:
            return f"{way}, pulling back" if lower else f"is in {_a(way)}, pulling back now"
        what = f"strong {way}" if x.volatile_trend else way
        return what if lower else f"is in {_a(what)}"
    if ref is not None and x.label == "range":
        return "pausing (ranging)"
    words = {"range": "ranging", "unclear": "choppy and undecided", "chaotic": "chaotic (very volatile)"}[
        x.label
    ]
    return words if lower else f"is {words}"


@dataclass
class _Prepared:
    tf: Timeframe
    bars: Bars
    close_ts: np.ndarray[Any, Any]  # int64 ns
    series: RegimeSeries
    ema200: np.ndarray[Any, Any]
    swings: list[Any]


class MTFBuilder:
    """Precomputes each layer once; ``context(at)`` then reads every layer at its last bar closed by ``at``."""

    def __init__(self, symbol: str, frames: dict[Timeframe, pd.DataFrame], stack: str | tuple[Timeframe, ...] = "swing",
                 *, digits: int = 5, bias_mode: BiasMode = "structure", asset_class: str | None = None,
                 settings: RegimeSettings | None = None) -> None:  # fmt: skip
        self.symbol = symbol
        self.stack_name = stack if isinstance(stack, str) else "custom"
        self.tfs = STACKS[stack] if isinstance(stack, str) else stack
        self.digits = digits
        self.bias_mode = bias_mode
        self.asset_class = asset_class
        self.layers: dict[Timeframe, _Prepared] = {}
        for tf in self.tfs:
            df = frames.get(tf)
            if df is None or df.empty:
                continue
            df = normalize(df)
            df = df[df["complete"]].reset_index(drop=True)  # a still-forming bar is never read
            if df.empty:
                continue
            b = Bars.from_frame(df, digits)
            self.layers[tf] = _Prepared(tf, b, pd.DatetimeIndex(df["ts_close"]).as_unit("ns").asi8,
                                        classify(b, settings), ema(b.c, 200), swings(b, 5))  # fmt: skip
        entry = self.layers.get(self.tfs[-1])
        self._minor = swings(entry.bars, 2) if entry else []
        self._breaks = breaks(entry.bars, self._minor) if entry else []

    def _bias(self, p: _Prepared, i: int) -> int:
        r = p.series
        st = int(r.direction[i]) if r.regime[i] == "trend" else int(r.structure[i])
        e200 = p.ema200[i]
        em = 0 if i < 199 or not np.isfinite(e200) else (1 if p.bars.c[i] > e200 else -1)
        if self.bias_mode == "structure":
            return st
        if self.bias_mode == "ema200":
            return em
        return st if st == em else 0

    def top_bias(self, at: datetime | pd.Timestamp) -> int:
        """Bias of the top layer at ``at`` (0 unless it is trending): the cheap part of ``context(at).bias``."""
        p = self.layers.get(self.tfs[0])
        if p is None:
            return 0
        i = int(np.searchsorted(p.close_ts, pd.Timestamp(at).as_unit("ns").value, side="right")) - 1
        if i < 0 or p.series.label(i) not in ("trend_up", "trend_down"):
            return 0
        return self._bias(p, i)

    def context(self, at: datetime | pd.Timestamp | None = None) -> MTFContext:
        entry = self.layers.get(self.tfs[-1])
        if at is None:
            at_ns = int(entry.close_ts[-1]) if entry is not None else 0
        else:
            at_ns = pd.Timestamp(at).as_unit("ns").value
        out: list[Layer] = []
        idx: dict[Timeframe, int] = {}
        for k, tf in enumerate(self.tfs):
            role = "bias" if k == 0 else ("entry" if k == len(self.tfs) - 1 else "setup")
            p = self.layers.get(tf)
            i = -1 if p is None else int(np.searchsorted(p.close_ts, at_ns, side="right")) - 1
            if p is None or i < 0:
                out.append(Layer(tf, role, None, "no_data", 0, 0, 0, "normal", False))
                continue
            idx[tf] = i
            r = p.series
            zones = (
                tuple(sr_zones(p.bars, p.swings, i, asset_class=self.asset_class)) if role != "entry" else ()
            )
            out.append(Layer(tf, role, pd.Timestamp(int(p.close_ts[i]), tz="UTC").to_pydatetime(), r.label(i),
                             int(r.direction[i]), self._bias(p, i), int(r.phase[i]), r.volatility[i],
                             r.volatile_trend(i), zones))  # fmt: skip
        if entry is not None and self.tfs[-1] in idx:
            ei = idx[self.tfs[-1]]
            price, a = float(entry.bars.c[ei]), float(entry.bars.atr_at(ei))
        else:
            top = next((self.layers[tf] for tf in self.tfs if tf in idx), None)
            ei = -1
            price = float(top.bars.c[idx[top.tf]]) if top else float("nan")
            a = float(top.bars.atr_at(idx[top.tf])) if top else float("nan")
        bias = out[0].bias
        last = next((d for d in reversed(self._breaks) if d.at <= ei), None) if ei >= 0 else None
        shift = bool(bias) and last is not None and last.direction == bias
        below = [z for x in out[:-1] for z in x.zones if z.kind in LEVEL_KINDS and z.top < price]
        above = [z for x in out[:-1] for z in x.zones if z.kind in LEVEL_KINDS and z.bottom > price]
        sup = max(below, key=lambda z: z.top, default=None)
        res = min(above, key=lambda z: z.bottom, default=None)
        return MTFContext(self.symbol, self.stack_name, tuple(out), price, a, self.digits, shift, sup, res,
                          {"last_break": None if last is None else {"kind": last.kind, "direction": last.direction,
                                                                     "price": fmt(last.price, self.digits)}})  # fmt: skip


def resample_stack(df: pd.DataFrame, stack: str | tuple[Timeframe, ...], asset_class: str | None = None,
                   ) -> dict[Timeframe, pd.DataFrame]:  # fmt: skip
    """Build every layer of a stack from one finer frame, with the right daily close for the market."""
    tfs = STACKS[stack] if isinstance(stack, str) else stack
    anchor: Anchor = "utc" if (asset_class or "").startswith("crypto") else "ny_close"
    out = {}
    for tf in tfs:
        r = resample(df, tf, anchor)
        out[tf] = r
    return out


def build(symbol: str, frames: dict[Timeframe, pd.DataFrame], stack: str | tuple[Timeframe, ...] = "swing",
          at: datetime | pd.Timestamp | None = None, **kw: Any) -> MTFContext:  # fmt: skip
    return MTFBuilder(symbol, frames, stack, **kw).context(at)
