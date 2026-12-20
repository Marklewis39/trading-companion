"""Honest trading costs for backtests (T13): spread, slippage, commission. Swaps and funding are charged by the
paper broker itself (rollover at 17:00 New York, triple on the contract's weekday; funding every 8 h).

- **Spread:** the bar's own historical spread when the data has one, else a typical spread for the market
  (user-editable), widened in the quiet Asian hours and around the daily rollover on intraday timeframes.
- **Slippage:** a few points plus a share of ATR on every market fill and stop, three times as much inside
  high-impact news windows.
- **Commission:** per lot per side from the account type (e.g. about $3 on a raw-spread "Zero" account), plus
  the exchange taker fee for crypto (charged by the paper broker from the contract spec).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd

from app.data.sessions import active_sessions
from app.domain import AssetClass, SymbolSpec, Timeframe
from app.domain.market_hours import NEW_YORK

# Typical retail spreads in price units on a standard account (HFM/IC-style), used when the data has none.
TYPICAL_SPREAD: dict[str, float] = {
    "EURUSD": 0.00012, "GBPUSD": 0.00016, "USDJPY": 0.014, "AUDUSD": 0.00014, "USDCAD": 0.00018,
    "USDCHF": 0.00016, "NZDUSD": 0.00018, "EURGBP": 0.00015, "EURJPY": 0.018, "GBPJPY": 0.025,
    "XAUUSD": 0.30, "XAGUSD": 0.03, "US30": 2.5, "US500": 0.6, "USTEC": 1.5, "NAS100": 1.5, "GER40": 1.5,
    "UK100": 1.2, "JP225": 8.0, "BTCUSD": 25.0, "ETHUSD": 2.5, "USOIL": 0.04,
}  # fmt: skip
FALLBACK_SPREAD_FRACTION = {AssetClass.FX: 0.00012, AssetClass.METAL: 0.00015, AssetClass.INDEX: 0.0001,
                            AssetClass.CRYPTO_SPOT: 0.0001, AssetClass.CRYPTO_PERP: 0.0001}  # fmt: skip


@dataclass(frozen=True)
class CostSettings:
    """All costs are on by default. ``enabled=False`` gives the "before costs" run used to show what costs do."""

    enabled: bool = True
    commission_per_lot_side: Decimal = Decimal(0)  # account currency; raw-spread accounts: about 3
    slippage_points: float = 1.0  # base, in points, per fill
    slippage_atr: float = 0.02  # plus this share of ATR(14) per fill
    news_slippage_multiple: float = 3.0
    news_window: timedelta = timedelta(minutes=15)  # each side of a high-impact release
    asia_spread_multiple: float = 1.5  # only Sydney/Tokyo open (intraday timeframes)
    rollover_spread_multiple: float = 3.0  # the hour around 17:00 New York (intraday timeframes)
    spreads: dict[str, float] = field(
        default_factory=dict
    )  # user overrides, price units, by canonical symbol
    multiple: float = 1.0  # T14 cost stress: 2.0 doubles spread, slippage, commission, fees and swap charges

    def describe(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "commission_per_lot_side": str(self.commission_per_lot_side),
                "slippage_points": self.slippage_points, "slippage_atr": self.slippage_atr,
                "news_slippage_multiple": self.news_slippage_multiple,
                "spreads": dict(sorted(self.spreads.items())), "multiple": self.multiple}  # fmt: skip


def typical_spread(spec: SymbolSpec, price: float, settings: CostSettings) -> float:
    """Spread in price units when the data has none: user override, typical table, then a share of price."""
    key = spec.canonical.upper()
    if key in settings.spreads:
        return settings.spreads[key]
    if key in TYPICAL_SPREAD:
        return TYPICAL_SPREAD[key]
    if spec.taker_fee is not None:  # exchange order book: about one tick
        return float(spec.tick_size)
    return price * FALLBACK_SPREAD_FRACTION.get(spec.asset_class, 0.0002)


def _session_multiple(ts: datetime, settings: CostSettings) -> float:
    ny = ts.astimezone(NEW_YORK)
    if abs((ny.hour + ny.minute / 60) - 17) <= 0.5:
        return settings.rollover_spread_multiple
    open_now = active_sessions(ts)
    if open_now and not ({"London", "New York"} & set(open_now)):
        return settings.asia_spread_multiple
    return 1.0


def spread_series(
    df: pd.DataFrame, spec: SymbolSpec, tf: Timeframe, settings: CostSettings
) -> np.ndarray[Any, Any]:
    """Spread (price units) at each bar's open. Historical spreads win; gaps use the typical spread with session
    widening on intraday timeframes (daily-and-up orders can be worked inside the day, so no widening there)."""
    n = len(df)
    if not settings.enabled:
        return np.zeros(n)
    hist = df["spread"].to_numpy(float) if "spread" in df else np.full(n, np.nan)
    base = typical_spread(spec, float(np.nanmedian(df["close"].to_numpy(float))), settings)
    out = np.where(np.isfinite(hist) & (hist > 0), hist, base)
    if tf.delta < timedelta(days=1) and spec.asset_class not in (
        AssetClass.CRYPTO_SPOT,
        AssetClass.CRYPTO_PERP,
    ):
        ts = pd.to_datetime(df["ts_open"], utc=True)
        mult = np.array([_session_multiple(t.to_pydatetime(), settings) for t in ts])
        out = np.where(np.isfinite(hist) & (hist > 0), out, out * mult)
    return (out * settings.multiple).astype(float)


class Slippage:
    """``(spec, now) -> price units`` for :class:`app.connectors.paper.PaperBroker`: base points plus a share of the
    latest ATR(14) seen before ``now``, times three inside high-impact news windows."""

    def __init__(self, settings: CostSettings, news: Sequence[datetime] = ()) -> None:
        self.settings = settings
        self._atr: dict[str, tuple[np.ndarray[Any, Any], np.ndarray[Any, Any]]] = {}
        self._news = np.array(sorted(pd.Timestamp(t).as_unit("ns").value for t in news), dtype=np.int64)

    def add(
        self, symbol: str, close_times: Sequence[datetime] | pd.Series, atr: np.ndarray[Any, Any]
    ) -> None:
        t = pd.DatetimeIndex(pd.to_datetime(close_times, utc=True)).as_unit("ns").asi8
        self._atr[symbol] = (t, np.nan_to_num(np.asarray(atr, float), nan=0.0))

    def points(self, spec: SymbolSpec, now: datetime) -> float:
        """Slippage in price units as a float (the fast path uses the same numbers)."""
        s = self.settings
        if not s.enabled:
            return 0.0
        t = pd.Timestamp(now).as_unit("ns").value
        atr = 0.0
        if spec.symbol in self._atr:
            times, vals = self._atr[spec.symbol]
            i = int(np.searchsorted(times, t, side="right")) - 1
            atr = float(vals[i]) if i >= 0 else 0.0
        slip = s.slippage_points * float(spec.point) + s.slippage_atr * atr
        if self._news.size:
            w = s.news_window.total_seconds() * 1e9
            j = int(np.searchsorted(self._news, t - w))
            if j < self._news.size and self._news[j] <= t + w:
                slip *= s.news_slippage_multiple
        return slip * s.multiple

    def __call__(self, spec: SymbolSpec, now: datetime) -> Decimal:
        slip = self.points(spec, now)
        ticks = round(slip / float(spec.tick_size))
        return spec.tick_size * ticks
