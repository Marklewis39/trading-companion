"""Backtests of markets not priced in the account's money (USDJPY, EURJPY in a dollar account)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd
import pytest

from app.domain import Bar, SwapMode, Timeframe
from app.lab.backtest.engine import Market, fingerprint, run_backtest
from app.lab.backtest.fast import prepare, simulate
from app.lab.backtest.fx import DatedFx, FxRates, fetch_rates, with_rates
from app.lab.backtest.suite import backtest
from app.lab.registry import LabRegistry
from app.strategies.library.trend import MaPullback, TurtleBreakout
from tests.factories import btcusdt, eurusd, usdjpy
from tests.lab.test_backtest import CFG, RELAXED, T0, Flipper, flat_rows, walk

D1 = Timeframe.D1


def mt5_yen(**kw: Any) -> Any:
    """As MT5 reports it: tick value in dollars at today's rate, swaps in points."""
    return usdjpy(**(dict(tick_value_ccy="USD", tick_value=Decimal("0.64"), swap_mode=SwapMode.POINTS,
                          swap_long=Decimal("8"), swap_short=Decimal("-20")) | kw))  # fmt: skip


def eurjpy(**kw: Any) -> Any:
    return mt5_yen(symbol="EURJPY", base="EUR", **kw)


@pytest.fixture(scope="module")
def yen() -> tuple[Market, Market]:
    return Market(mt5_yen(), walk(11, 100.0)), Market(eurjpy(), walk(12, 130.0))


def test_a_rate_is_only_known_once_its_candle_has_closed() -> None:
    df = flat_rows(3).assign(close=[100.0, 125.0, 200.0])
    r = FxRates.from_bars(mt5_yen(), df, D1, "USD")
    assert r is not None and (r.ccy, r.account) == ("JPY", "USD")
    opens = pd.DatetimeIndex(df["ts_open"])
    assert r.at(opens + timedelta(hours=23)).tolist() == [1 / 100, 1 / 100, 1 / 125]
    assert r.at(opens + timedelta(days=1)).tolist() == [1 / 100, 1 / 125, 1 / 200]
    fx = DatedFx([r], "USD")
    fx.set_time(T0 + timedelta(days=1, hours=1))
    assert fx.convert(Decimal(500), "JPY", "USD") == 5 and fx.convert(Decimal(5), "USD", "JPY") == 500
    with pytest.raises(KeyError):
        fx.convert(Decimal(1), "CHF", "USD")


def test_profit_uses_the_rate_of_the_day_not_todays() -> None:
    """One lot, a 1-yen move: $1,000 when a dollar costs 100 yen, $500 when it costs 200."""
    df = flat_rows(60)
    late = df.index >= 30
    for col in ("open", "high", "low", "close"):
        df.loc[late, col] += 100
    m = with_rates([Market(mt5_yen(tick_value=Decimal("0.5")), df)], D1, "USD")[0]
    assert m.spec.tick_value == 100 and m.spec.tick_value_ccy == "JPY" and m.spec.swap_ccy == "USD"
    inp = prepare(m, CFG)
    assert inp.vpu[10] == pytest.approx(1000) and inp.vpu[50] == pytest.approx(500)
    assert inp.swap_long[10] == pytest.approx(8) and inp.swap_long[50] == pytest.approx(4)
    assert with_rates([m], D1, "USD")[0] == m  # already done: unchanged


def test_money_swaps_stay_in_the_account_currency() -> None:
    m = Market(mt5_yen(swap_mode=SwapMode.MONEY, swap_long=Decimal("-6")), flat_rows(60))
    assert set(prepare(m, CFG).swap_long.tolist()) == {-6.0}
    res = run_backtest(Flipper(), m, CFG)
    nights = {-6.0 * n for n in range(1, 8)}
    assert res.trades and all(round(t.swap / t.lots, 6) in nights for t in res.trades if t.swap)
    assert any(t.swap for t in res.trades)


@pytest.mark.parametrize("cls", [TurtleBreakout, MaPullback], ids=lambda c: c.id)
def test_both_simulators_agree_on_yen_markets(cls: Any, yen: tuple[Market, Market]) -> None:
    for m in with_rates(yen, D1, "USD"):
        event = run_backtest(cls(), m, CFG)
        assert event.trades
        assert abs(event.total_return - simulate(cls(), m, CFG).total_return) <= 0.01, m.symbol
        change = event.equity["equity"].iloc[-1] - float(CFG.start_balance)
        assert sum(t.net for t in event.trades) == pytest.approx(change, abs=0.01)


def test_risk_per_trade_is_right_in_dollars(yen: tuple[Market, Market]) -> None:
    res = run_backtest(TurtleBreakout(), yen[0], CFG)
    risks = [t.risk_money for t in res.trades if t.risk_money]
    assert risks and max(risks) <= 1.3 * float(CFG.start_balance * RELAXED.risk_per_trade)


def test_full_report_for_a_yen_cross_and_a_changed_rate_changes_the_fingerprint(
    yen: tuple[Market, Market], tmp_path: Any
) -> None:
    reg = LabRegistry(tmp_path / "lab.db")
    _, doc = backtest(TurtleBreakout(), list(yen), CFG, seeds=3, registry=reg)
    reg.close()
    assert doc["metrics"]["trades"] > 0
    m = with_rates(yen, D1, "USD")[1]
    assert m.rates is not None
    other = replace(m, rates=replace(m.rates, rates=m.rates.rates * 1.01))
    assert fingerprint([TurtleBreakout()], [m], CFG) != fingerprint([TurtleBreakout()], [other], CFG)


async def test_a_cross_reads_the_extra_pair_or_says_what_is_missing(yen: tuple[Market, Market]) -> None:
    asked = []

    async def get_bars(symbol: str) -> list[Bar]:
        asked.append(symbol)
        at = datetime(2016, 1, 4, tzinfo=UTC)
        p = Decimal(125)
        return [Bar(ts_open=at, ts_close=at + D1.delta, open=p, high=p, low=p, close=p)]

    got = await fetch_rates([yen[1]], [eurusd(), eurjpy(), mt5_yen()], get_bars, D1, "USD")
    assert asked == ["USDJPY"] and got[0].rates is not None and got[0].rates.rates.tolist() == [1 / 125]
    with pytest.raises(ValueError, match=r"EURJPY is priced in JPY.*Market Watch"):
        await fetch_rates([yen[1]], [eurusd(), eurjpy()], get_bars, D1, "USD")
    with pytest.raises(ValueError, match="JPY against USD"):  # the engine itself says so too
        with_rates([yen[1]], D1, "USD")


def test_dollar_stablecoins_count_as_dollars_and_dollar_markets_are_untouched() -> None:
    coin = with_rates([Market(btcusdt(), walk(3, 100.0, 300))], D1, "USD")[0]
    assert coin.rates is not None and np.all(coin.rates.rates == 1.0)
    m = Market(eurusd(), walk(7, 1.1, 300))
    assert with_rates([m], D1, "USD")[0] is m
