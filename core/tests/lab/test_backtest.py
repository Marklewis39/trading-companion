"""T13: event-driven backtester, costs, metrics, fast path, benchmarks, look-ahead canary, reports."""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import numpy as np
import pandas as pd
import pytest

from app.domain import RiskSettings, SwapMode, Timeframe
from app.lab.backtest.__main__ import crypto_spec, find_strategy
from app.lab.backtest.benchmarks import buy_and_hold, random_entries
from app.lab.backtest.canary import replay_check
from app.lab.backtest.engine import BacktestConfig, Market, data_version, fingerprint, run_backtest
from app.lab.backtest.fast import simulate
from app.lab.backtest.suite import backtest
from app.lab.costs import CostSettings, Slippage, spread_series, typical_spread
from app.lab.metrics import compute, drawdowns, longest_losing_streak, sharpe, sortino
from app.lab.registry import LabRegistry
from app.lab.report import save, to_html, verdict
from app.strategies import Rationale, Signal, Strategy
from app.strategies.library.trend import MaPullback, TurtleBreakout
from tests.data.helpers import make_bars
from tests.factories import eurusd, xauusd

T0 = datetime(2016, 1, 1, tzinfo=UTC)
RELAXED = RiskSettings(max_drawdown_halt=Decimal("0.5"), daily_loss_lock=Decimal("0.1"),
                       weekly_loss_lock=Decimal("0.5"))  # fmt: skip
CFG = BacktestConfig(Timeframe.D1, start_balance=Decimal(100_000), risk=RELAXED)


def walk(seed: int, price: float, days: int = 3000) -> pd.DataFrame:
    df = make_bars(
        T0, T0 + timedelta(days=days), Timeframe.D1, seed=seed, vol=0.0003, price=price, fx_hours=True
    )
    return df.drop(columns=["spread"])


def silver() -> Any:
    return xauusd(symbol="XAGUSD", base="XAG", swap_long=Decimal("-5"), swap_short=Decimal("1"))


@pytest.fixture(scope="module")
def markets() -> list[Market]:
    return [
        Market(xauusd(), walk(5, 2000.0)),
        Market(eurusd(), walk(7, 1.1)),
        Market(silver(), walk(9, 25.0)),
    ]


def flat_rows(
    n: int, price: float = 100.0, start: datetime = T0, tf: Timeframe = Timeframe.D1
) -> pd.DataFrame:
    """Every bar opens and closes at ``price``; range +-0.5. Daily bars skip weekends (markets closed)."""
    t: list[datetime] = []
    k = 0
    while len(t) < n:
        ts = start + k * tf.delta
        k += 1
        if tf is not Timeframe.D1 or ts.weekday() < 5:
            t.append(ts)
    return pd.DataFrame({"ts_open": t, "open": price, "high": price + 0.5, "low": price - 0.5, "close": price,
                         "tick_volume": 100})  # fmt: skip


def us30() -> Any:
    from app.domain import AssetClass

    return xauusd(symbol="US30", asset_class=AssetClass.INDEX, base="US30", swap_mode=SwapMode.NONE,
                  contract_size=Decimal(1))  # fmt: skip


class Flipper(Strategy):
    """Test strategy: buy every 4th bar, exit two bars later. On flat prices it makes exactly nothing before costs."""

    id = "test_flipper"
    name = "Flipper"
    description = "Test strategy"
    family = "test"
    timeframes: ClassVar[frozenset[str]] = frozenset()

    def warmup(self) -> int:
        return 20

    def on_bar(self, ctx: Any) -> Iterator[Signal]:
        why = Rationale()
        why.note("test")
        if ctx.trade is None and ctx.t % 4 == 0:
            yield self.entry(ctx, 1, stop=ctx.close - 3.0, why=why, confidence=0.5)
        elif ctx.trade is not None and ctx.t - ctx.trade.opened_at >= 2:
            yield self.exit(ctx, why)


class Peeker(Strategy):
    """Cheats: buys when TOMORROW's close is higher. The replay check must catch it."""

    id = "test_peeker"
    name = "Peeker"
    description = "Cheating test strategy"
    family = "test"

    def warmup(self) -> int:
        return 20

    def on_bar(self, ctx: Any) -> Iterator[Signal]:
        c = ctx.f.df["close"].to_numpy(float)
        t = ctx.t
        if ctx.trade is None and t + 1 < len(c) and c[t + 1] > c[t]:
            why = Rationale()
            why.note("peeks")
            yield self.entry(ctx, 1, stop=c[t] * 0.98, targets=[c[t] * 1.04], why=why, confidence=0.5)


# ---------------------------------------------------------------- metrics (hand-computed)


def test_metrics_match_hand_computed_values() -> None:
    days = pd.date_range("2024-01-01 21:00", periods=4, freq="D", tz="UTC")
    eq = pd.DataFrame(
        {"time": days, "equity": [10_100.0, 9_999.0, 10_200.0, 10_302.0], "open_positions": [1, 1, 0, 0]}
    )
    trades = [SimpleNamespace(net=n, gross=n + 2, r=n / 50, commission=-1.0, swap=0.0, spread_cost=1.0,
                              slippage_cost=0.0) for n in (100.0, -50.0, -30.0, 80.0)]  # fmt: skip
    m = compute(eq, trades, 10_000.0)
    r = np.array([0.01, 9_999 / 10_100 - 1, 10_200 / 9_999 - 1, 10_302 / 10_200 - 1])
    assert m["total_return"] == pytest.approx(0.0302)
    assert m["max_drawdown"] == pytest.approx(1 - 9_999 / 10_100)
    assert m["sharpe"] == pytest.approx(r.mean() / r.std(ddof=1) * math.sqrt(252))
    assert m["sortino"] == pytest.approx(
        r.mean() / math.sqrt(np.mean(np.minimum(r, 0) ** 2)) * math.sqrt(252)
    )
    assert m["win_rate"] == 0.5 and m["profit_factor"] == pytest.approx(180 / 80)
    assert m["avg_win"] == 90 and m["avg_loss"] == -40 and m["expectancy_r"] == pytest.approx(100 / 4 / 50)
    assert m["longest_losing_streak"] == 2 and m["time_in_market"] == 0.5
    assert (
        m["gross_pnl"] == pytest.approx(108)
        and m["costs"] == pytest.approx(8)
        and m["cost_share"] == pytest.approx(8 / 108)
    )
    assert m["ulcer_index"] == pytest.approx(math.sqrt(((1 - 9_999 / 10_100) * 100) ** 2 / 5))
    assert m["calmar"] == pytest.approx(m["cagr"] / m["max_drawdown"])


def test_drawdown_duration_and_small_helpers() -> None:
    idx = pd.date_range("2024-01-01", periods=6, freq="D", tz="UTC")
    _, depth, days = drawdowns(pd.Series([100, 110, 99, 105, 111, 108], index=idx, dtype=float))
    assert (
        depth == pytest.approx(0.1) and days == 3.0
    )  # peak on day 1, new high on day 4; then 1 day open at the end
    assert longest_losing_streak([1, -1, -2, 3, -1, -1, -1]) == 3
    assert sharpe([0.01]) is None and sortino([0.01, 0.02]) is None  # no downside: undefined


# ---------------------------------------------------------------- costs


def test_spreads_use_history_first_then_typical_with_asian_widening() -> None:
    spec = eurusd()
    df = flat_rows(
        4, 1.1, start=datetime(2026, 12, 8, 1, 0, tzinfo=UTC), tf=Timeframe.H1
    )  # 01:00 UTC: Asia only
    df["spread"] = [0.0002, np.nan, np.nan, 0.0003]
    s = spread_series(df, spec, Timeframe.H1, CostSettings())
    assert (
        s[0] == 0.0002
        and s[3] == 0.0003
        and s[1] == pytest.approx(typical_spread(spec, 1.1, CostSettings()) * 1.5)
    )
    assert spread_series(df, spec, Timeframe.H1, CostSettings(enabled=False)).tolist() == [0, 0, 0, 0]
    assert typical_spread(spec, 1.1, CostSettings(spreads={"EURUSD": 0.0001})) == 0.0001


def test_slippage_grows_with_atr_and_triples_near_news() -> None:
    spec = eurusd()
    news = datetime(2026, 12, 8, 13, 30, tzinfo=UTC)
    s = Slippage(CostSettings(slippage_points=1, slippage_atr=0.1), [news])
    s.add("EURUSD", [datetime(2026, 12, 8, 12, tzinfo=UTC)], np.array([0.001]))
    quiet = s.points(spec, datetime(2026, 12, 8, 12, 30, tzinfo=UTC))
    assert quiet == pytest.approx(0.00001 + 0.0001)
    assert s.points(spec, news + timedelta(minutes=10)) == pytest.approx(3 * quiet)
    assert s(spec, news) == Decimal("0.00033")  # on the tick grid
    assert Slippage(CostSettings(enabled=False)).points(spec, news) == 0.0


# ---------------------------------------------------------------- the event engine


def test_orders_fill_at_the_next_open_with_spread_and_slippage() -> None:
    df = flat_rows(40)
    df.loc[21, ["open", "high", "close"]] = [101.0, 101.5, 101.0]  # the bar after the first signal (bar 20)
    cfg = BacktestConfig(Timeframe.D1, start_balance=Decimal(100_000), risk=RELAXED,
                         costs=CostSettings(spreads={"US30": 0.4}, slippage_points=10, slippage_atr=0))  # fmt: skip
    res = run_backtest(Flipper(), Market(us30(), df), cfg)
    t = res.trades[0]
    assert t.open_time == df["ts_open"][21] and t.open_price == pytest.approx(101.0 + 0.4 + 0.10)
    assert t.reason == "exit signal" and t.close_time == df["ts_open"][23]


def test_flat_before_costs_loses_after_costs() -> None:
    """Acceptance: a strategy that makes nothing before costs must lose money after them."""
    m = Market(us30(), flat_rows(300))
    before = run_backtest(
        Flipper(), m, BacktestConfig(Timeframe.D1, risk=RELAXED, costs=CostSettings(enabled=False))
    )
    after = run_backtest(Flipper(), m, BacktestConfig(Timeframe.D1, risk=RELAXED,
                                                      costs=CostSettings(commission_per_lot_side=Decimal(3),
                                                                         spreads={"US30": 0.1})))  # fmt: skip
    assert len(before.trades) == len(after.trades) >= 30
    assert before.total_return == pytest.approx(0, abs=1e-12)
    assert after.total_return < 0 and all(t.net < 0 for t in after.trades)
    assert sum(t.gross for t in after.trades) == pytest.approx(
        0, abs=1e-6
    )  # the cost estimates explain it all
    assert (
        verdict({"trades": 60, "gross_pnl": 50.0, "net_pnl": -20.0}, None)[1]
        == "Profitable before costs, not after costs."
    )


def test_stop_is_assumed_first_when_a_bar_touches_stop_and_target() -> None:
    df = flat_rows(30)
    df.loc[21, ["high", "low"]] = [
        110.0,
        90.0,
    ]  # the position opens at 100; this bar reaches stop 97 AND target 106

    class WithTarget(Flipper):
        id = "test_target"

        def on_bar(self, ctx: Any) -> Iterator[Signal]:
            if ctx.t == 20:
                why = Rationale()
                why.note("x")
                yield self.entry(ctx, 1, stop=97.0, targets=[106.0], why=why, confidence=0.5)

    res = run_backtest(WithTarget(), Market(us30(), df), BacktestConfig(Timeframe.D1, risk=RELAXED,
                                                                         costs=CostSettings(enabled=False)))  # fmt: skip
    (t,) = res.trades
    assert t.reason == "stop_loss" and t.close_price == 97.0  # the entry bar spanned both: stop first


def test_live_risk_rules_apply_in_backtests(markets: list[Market]) -> None:
    small = run_backtest(
        TurtleBreakout(), markets[0], BacktestConfig(Timeframe.D1, start_balance=Decimal(1_000))
    )
    assert any(
        "smallest size" in k for k in small.rejections
    )  # min lot would risk too much on a tiny account
    one = BacktestConfig(
        Timeframe.D1,
        start_balance=Decimal(100_000),
        risk=RELAXED.model_copy(update={"max_open_positions": 1}),
    )
    port = run_backtest(TurtleBreakout(), markets, one)
    assert any(k.startswith("Already 1 open") for k in port.rejections)  # one shared account across markets
    assert port.equity["open_positions"].max() == 1


def test_same_inputs_same_result_and_fingerprint(markets: list[Market]) -> None:
    a, b = run_backtest(MaPullback(), markets[1], CFG), run_backtest(MaPullback(), markets[1], CFG)
    assert a.fingerprint == b.fingerprint and [t.to_dict() for t in a.trades] == [
        t.to_dict() for t in b.trades
    ]
    assert fingerprint([MaPullback(target_r=3.0)], [markets[1]], CFG) != a.fingerprint
    df2 = markets[1].df.copy()
    df2.loc[100, "close"] *= 1.0001
    assert data_version(df2) != data_version(markets[1].df)


# ---------------------------------------------------------------- fast path


@pytest.mark.parametrize("cls", [TurtleBreakout, MaPullback], ids=lambda c: c.id)
def test_fast_path_agrees_with_the_event_engine(cls: Any, markets: list[Market]) -> None:
    """Acceptance: total return within 1% for S1/S3 on 3 symbols."""
    for m in markets:
        event = run_backtest(cls(), m, CFG).total_return
        fast = simulate(cls(), m, CFG).total_return
        assert abs(event - fast) <= 0.01, (m.symbol, event, fast)


# ---------------------------------------------------------------- benchmarks and the canary


def test_random_entry_benchmark_is_seeded_and_buy_and_hold_is_price_return(markets: list[Market]) -> None:
    m = markets[1]
    a = random_entries(TurtleBreakout(), m, CFG, seeds=20)
    b = random_entries(TurtleBreakout(), m, CFG, seeds=20)
    assert a.returns == b.returns and len(a.returns) == 20 and len(set(a.returns)) > 5
    assert 0 < (a.p_value or 0) <= 1 and a.to_dict()["runs"] == 20
    c = m.df["close"].to_numpy(float)
    assert buy_and_hold(m, CFG)["total_return"] == pytest.approx(c[-1] / c[0] - 1)


def test_lookahead_canary_catches_a_strategy_that_peeks(markets: list[Market]) -> None:
    """Acceptance: a strategy that peeks one bar ahead is caught by the replay harness."""
    bad = replay_check(Peeker(), markets[0], Timeframe.D1)
    assert not bad.ok and "Look-ahead" in bad.text
    good = replay_check(TurtleBreakout(), markets[0], Timeframe.D1)
    assert good.ok and len(good.cuts) >= 3


# ---------------------------------------------------------------- suite, report, CLI


def test_full_backtest_report(markets: list[Market], tmp_path: Path) -> None:
    res, doc = backtest(TurtleBreakout(), markets[:2], CFG, seeds=10)
    assert doc["verdict"]["text"] and doc["verdict"]["level"] in {"good", "mixed", "bad"}
    assert doc["benchmarks"]["random"]["runs"] == 10 and doc["replay"].startswith("No look-ahead")
    assert doc["metrics"]["trades"] == len(res.trades) and doc["fingerprint"] == res.fingerprint
    assert set(doc["costs"]) == {"spread", "slippage", "commission", "swap_and_funding"}
    page = to_html(doc)
    assert "Where the money went" in page and doc["verdict"]["text"] in page and "<svg" in page
    j, h = save(doc, tmp_path)
    assert j.exists() and h.exists() and j.stem == h.stem


def test_verdicts_are_plain_and_honest() -> None:
    assert verdict({"trades": 0}, None)[1].startswith("No trades")
    assert (
        verdict({"trades": 80, "gross_pnl": -5.0, "net_pnl": -9.0}, None)[1]
        == "Lost money even before costs."
    )
    lvl, text = verdict({"trades": 80, "gross_pnl": 9.0, "net_pnl": 5.0}, {"random": {"beaten_share": 0.6}})
    assert lvl == "mixed" and "no evidence of an edge" in text
    lvl, text = verdict({"trades": 12, "gross_pnl": 9.0, "net_pnl": 5.0}, {"random": {"beaten_share": 0.99}})
    assert lvl == "mixed" and "too few to judge" in text


def test_cli_helpers() -> None:
    assert find_strategy("S1") is TurtleBreakout and find_strategy("s3_ma_pullback") is MaPullback
    with pytest.raises(SystemExit):
        find_strategy("s99")
    spec = crypto_spec("BTC/USDT")
    assert spec.taker_fee == Decimal("0.001") and spec.is_24_7


def test_closed_trades_explain_the_whole_equity_change(markets: list[Market]) -> None:
    """Open trades are closed at the last price, so the trade list adds up to the account's change."""
    res = run_backtest(TurtleBreakout(), markets, CFG)
    assert res.equity["open_positions"].iloc[-1] == 0
    change = res.equity["equity"].iloc[-1] - float(CFG.start_balance)
    assert sum(t.net for t in res.trades) == pytest.approx(change, abs=0.01)
    assert any(t.reason == "end of test" for t in res.trades) or res.equity["open_positions"].iloc[-2] == 0


def test_a_test_ending_at_fridays_close_still_closes_its_trades(markets: list[Market]) -> None:
    """The market shuts at the moment the last candle ends, and a shut market refuses orders."""
    ends = set()
    for back in range(1, 8):
        cut = [replace(m, df=m.df.iloc[: len(m.df) - back].reset_index(drop=True)) for m in markets]
        res = run_backtest(TurtleBreakout(), cut, CFG)
        ends.add(res.end.weekday())
        assert res.equity["open_positions"].iloc[-1] == 0
        change = res.equity["equity"].iloc[-1] - float(CFG.start_balance)
        assert sum(t.net for t in res.trades) == pytest.approx(change, abs=0.01)
    assert 4 in ends  # a Friday was among them


def test_a_market_without_trades_does_not_cancel_the_random_comparison(markets: list[Market]) -> None:
    short = replace(markets[2], df=markets[2].df.iloc[:40].reset_index(drop=True))  # shorter than the warm-up
    _, alone = backtest(TurtleBreakout(), markets[:2], CFG, seeds=5, registry=LabRegistry())
    _, both = backtest(TurtleBreakout(), [*markets[:2], short], CFG, seeds=5, registry=LabRegistry())
    assert both["benchmarks"]["random"]["runs"] == 5
    assert both["benchmarks"]["random"]["median"] == pytest.approx(alone["benchmarks"]["random"]["median"])
    _, none = backtest(TurtleBreakout(), short, CFG, seeds=5, registry=LabRegistry())
    assert none["benchmarks"]["random"]["runs"] == 0  # nothing traded: nothing to compare
