"""Dated currency conversion for backtests: USDJPY in a dollar account earns yen, worth a different number of
dollars each year.

A rate is only ever the last price already known at that moment (the close of the latest finished candle), so
conversion cannot look ahead. Before the first known rate, the first one is used.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from app.data.frames import bars_to_frame
from app.domain import Bar, SymbolSpec, Timeframe

if TYPE_CHECKING:
    from app.lab.backtest.engine import Market


@dataclass(frozen=True)
class FxRates:
    """What one unit of ``ccy`` is worth in ``account``, at each candle close."""

    ccy: str
    account: str
    times: np.ndarray[Any, np.dtype[np.int64]]  # UTC nanoseconds
    rates: np.ndarray[Any, np.dtype[np.float64]]

    @classmethod
    def from_bars(cls, spec: SymbolSpec, df: pd.DataFrame, tf: Timeframe, account: str) -> FxRates | None:
        """Rates from a currency pair's own candles; None if the pair does not involve ``account``."""
        if spec.asset_class.value != "fx" or account not in (spec.base, spec.quote) or df.empty:
            return None
        close = df["close"].to_numpy(float)
        ccy = spec.base if spec.quote == account else spec.quote
        times = pd.DatetimeIndex(pd.to_datetime(df["ts_open"], utc=True) + tf.delta).as_unit("ns").asi8
        return cls(ccy, account, np.asarray(times), close if spec.quote == account else 1.0 / close)

    def at(self, times: pd.DatetimeIndex) -> np.ndarray[Any, np.dtype[np.float64]]:
        i = np.searchsorted(self.times, times.as_unit("ns").asi8, side="right") - 1
        return np.asarray(self.rates[np.maximum(i, 0)])


class DatedFx:
    """The app's currency converter, set to one moment of the test at a time."""

    def __init__(self, rates: Iterable[FxRates], account: str) -> None:
        self.account = account
        self._rates = {r.ccy: r for r in rates}
        self._now: dict[str, Decimal] = {}

    def set_time(self, now: datetime) -> None:
        at = pd.DatetimeIndex([now])
        self._now = {c: Decimal(repr(float(r.at(at)[0]))) for c, r in self._rates.items()}

    def convert(self, amount: Decimal, from_ccy: str, to_ccy: str) -> Decimal:
        if from_ccy == to_ccy:
            return amount
        if to_ccy == self.account and from_ccy in self._now:
            return amount * self._now[from_ccy]
        if from_ccy == self.account and to_ccy in self._now:
            return amount / self._now[to_ccy]
        raise KeyError(f"No FX rate for {from_ccy}->{to_ccy}")


DOLLARS = frozenset({"USD", "USDT", "USDC"})  # stablecoins count as one dollar


def rate_symbol(ccy: str, account: str, specs: Iterable[SymbolSpec]) -> SymbolSpec | None:
    """The currency pair that turns ``ccy`` into the account's money (USDJPY for yen in a dollar account)."""
    return next(
        (s for s in specs if s.asset_class.value == "fx" and {s.base, s.quote} == {ccy, account}), None
    )


def missing_rate(spec: SymbolSpec, account: str) -> str:
    return (f"{spec.symbol} is priced in {spec.quote}, and testing it needs the price history of {spec.quote} against "
            f"{account}. Add that currency pair to Market Watch in MetaTrader 5 and try again.")  # fmt: skip


async def fetch_rates(
    markets: Sequence[Market],
    specs: Sequence[SymbolSpec],
    get_bars: Callable[[str], Awaitable[list[Bar]]],
    tf: Timeframe,
    account: str,
) -> list[Market]:
    """``with_rates``, reading the extra currency pair (USDJPY for EURJPY in dollars) from the broker when needed."""
    known: dict[str, FxRates] = {}
    out = []
    for m in markets:
        ccy = m.spec.quote
        if ccy != account and {m.spec.base, ccy} != {ccy, account} and not {ccy, account} <= DOLLARS:
            if ccy not in known:
                pair = rate_symbol(ccy, account, specs)
                bars = [b for b in await get_bars(pair.symbol) if b.complete] if pair is not None else []
                rates = FxRates.from_bars(pair, bars_to_frame(bars), tf, account) if pair and bars else None
                if rates is None:
                    raise ValueError(missing_rate(m.spec, account))
                known[ccy] = rates
            m = replace(m, rates=known[ccy])
        out.append(m)
    return with_rates(out, tf, account)


def with_rates(markets: Sequence[Market], tf: Timeframe, account: str) -> list[Market]:
    """Attach dated rates to every market not priced in the account's money, taken from the market itself (USDJPY)
    or another one in the test. Its tick value is restated in its own currency: brokers report it in account money
    at today's rate, which is wrong for past years."""
    out = []
    for m in markets:
        if m.rates is None and m.spec.quote != account:
            found = (FxRates.from_bars(o.spec, o.df, tf, account) for o in [m, *markets])
            rates = next((r for r in found if r is not None and r.ccy == m.spec.quote), None)
            if rates is None and {m.spec.quote, account} <= DOLLARS:
                rates = FxRates(m.spec.quote, account, np.zeros(1, np.int64), np.ones(1))
            if rates is None:
                raise ValueError(missing_rate(m.spec, account))
            m = replace(m, rates=rates)
        if m.rates is not None and m.spec.tick_value_ccy == account != m.spec.quote:
            s = m.spec
            reported = s.tick_value / Decimal(repr(float(m.rates.rates[-1])))  # today's rate taken out again
            exact = s.contract_size * s.tick_size
            value = exact if abs(reported / exact - 1) < Decimal("0.05") else reported
            m = replace(m, spec=s.model_copy(update={"tick_value": value, "tick_value_ccy": s.quote,
                                                     "swap_ccy": s.swap_ccy or account}))  # fmt: skip
        out.append(m)
    return out
