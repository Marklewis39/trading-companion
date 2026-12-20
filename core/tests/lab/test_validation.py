"""T14: validation statistics, the trial registry, the approval gate and live monitoring."""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app.domain import Side
from app.journal.notify import Kind, Notifier
from app.journal.trades import TradeJournal, TradeRecord
from app.lab import stats
from app.lab.backtest import __main__ as cli
from app.lab.backtest.engine import Market
from app.lab.backtest.suite import backtest
from app.lab.costs import CostSettings, Slippage, spread_series
from app.lab.monitor import ApprovalMonitor, breach
from app.lab.registry import REVALIDATE_AFTER, Approval, ApprovalStatus, LabRegistry
from app.lab.validation import (
    PaperTrade,
    ValidationSettings,
    _paper_item,
    grid,
    neighbours,
    related_symbols,
    save,
    summary,
    sync_status,
    to_html,
    validate,
)
from app.strategies import Rationale, Signal, Strategy
from app.strategies.base import Param
from app.strategies.library.trend import MaPullback, TurtleBreakout
from app.strategies.status import Status, StatusStore
from tests.factories import eurusd, xauusd
from tests.lab.test_backtest import CFG, silver, walk

FAST = ValidationSettings(seeds=30, check_lookahead=False)
NOW = datetime(2026, 12, 15, tzinfo=UTC)


class Soup(Strategy):
    """Random 'indicator soup': each seed is a different meaningless rule. Optimising over seeds overfits."""

    id = "test_soup"
    name = "Indicator soup"
    description = "Overfit test strategy"
    family = "test"
    params = (Param("seed", 0, choices=tuple(range(40)), help="which random rule"),)

    def warmup(self) -> int:
        return 30

    def on_bar(self, ctx: Any) -> Iterator[Signal]:
        h = (self.p["seed"] * 7919 + ctx.t * 104729) % 997
        why = Rationale()
        why.note("soup")
        if ctx.trade is None and h < 40:
            atr = float(ctx.ind("atr", 14)[-1])
            side = 1 if h % 2 else -1
            yield self.entry(ctx, side, stop=ctx.close - side * 2 * atr, targets=[ctx.close + side * 3 * atr],
                             why=why, confidence=0.5)  # fmt: skip
        elif ctx.trade is not None and ctx.t - ctx.trade.opened_at >= 10:
            yield self.exit(ctx, why)


@pytest.fixture(scope="module")
def basket() -> list[Market]:
    return [Market(xauusd(), walk(5, 2000.0)), Market(eurusd(), walk(7, 1.1))]


# ---------------------------------------------------------------- statistics


def test_psr_and_deflated_sharpe_behave_as_published() -> None:
    rng = np.random.default_rng(1)
    good = rng.normal(0.001, 0.01, 2500)  # annual Sharpe about 1.6
    assert stats.psr(good) > 0.99
    assert stats.psr(rng.normal(0, 0.01, 2500)) < 0.95
    # more trials, higher bar
    assert stats.expected_max_sharpe(1, 0.001) == 0
    e10, e1000 = stats.expected_max_sharpe(10, 0.001), stats.expected_max_sharpe(1000, 0.001)
    assert 0 < e10 < e1000
    # with sd 1 and 1000 trials the expected best is about 3.26 (Bailey & Lopez de Prado, 2014)
    assert stats.expected_max_sharpe(1000, 1.0) == pytest.approx(3.26, abs=0.02)
    d1, _ = stats.dsr(good, 1, 0.0)
    d2, bench = stats.dsr(good, 500, (0.02) ** 2)
    assert d2 < d1 and bench > 0
    # negative skew and fat tails widen the error, so PSR drops
    skewed = np.where(rng.random(2500) < 0.02, -0.06, 0.0018)
    assert stats.moments(skewed)[0] < -3
    assert stats.min_track_record(good) < stats.min_track_record(good * 0.5 + rng.normal(0, 0.01, 2500))
    assert math.isinf(stats.min_track_record(-good))


def test_pbo_is_high_for_noise_and_low_for_a_real_edge() -> None:
    rng = np.random.default_rng(3)
    noise = rng.normal(0, 0.01, (1000, 30))
    p_noise, logits = stats.pbo(noise)
    assert 0.3 < p_noise < 0.8 and logits.size == 12870
    edge = noise.copy()
    edge[:, 7] += 0.002  # one configuration really works
    p_edge, _ = stats.pbo(edge)
    assert p_edge < 0.05
    assert math.isnan(stats.pbo(noise[:, :1])[0])


def test_bootstrap_bands_and_drawdown_in_r() -> None:
    assert stats.drawdown_r(np.array([1, -1, -1, 2, -3])) == 3
    assert stats.drawdown_r(np.array([-1.0, -1.0])) == 2
    b = stats.bootstrap_bands(np.array([2.0, -1.0, -1.0, 1.5, -1.0]), 30)
    assert b["sum_p5"] < 0 < b["sum_p95"] and b["dd_p95"] > 3 and b["mean_p5"] < 0.1
    assert stats.welch_t(np.full(20, -1.0) + np.arange(20) * 0.01, np.ones(20) + np.arange(20) * 0.01) < -10


def test_cost_multiple_doubles_spread_and_slippage(basket: list[Market]) -> None:
    m = basket[0]
    one, two = CostSettings(), CostSettings(multiple=2.0)
    from app.domain import Timeframe

    assert np.allclose(
        spread_series(m.df, m.spec, Timeframe.D1, two), 2 * spread_series(m.df, m.spec, Timeframe.D1, one)
    )
    s1, s2 = Slippage(one), Slippage(two)
    assert s2.points(m.spec, NOW) == pytest.approx(2 * s1.points(m.spec, NOW))
    assert two.describe()["multiple"] == 2.0


def test_grid_and_neighbours() -> None:
    g = grid(TurtleBreakout())
    assert g[0] == TurtleBreakout().p and len(g) == len({json.dumps(x, sort_keys=True) for x in g}) == 16
    assert len(grid(MaPullback(), 20)) == 20  # capped by a seeded sample, defaults first
    assert grid(MaPullback(), 20) == grid(MaPullback(), 20)
    near = neighbours(TurtleBreakout(), TurtleBreakout().p, 0.2)
    assert sorted(n["stop_atr"] for n in near) == [1.6, 2.4]
    assert related_symbols(["EURUSD", "XAUUSD"]) == ["GBPUSD", "AUDUSD", "XAGUSD"]


# ---------------------------------------------------------------- the lab


def test_an_overfit_strategy_is_rejected_by_dsr_and_pbo(basket: list[Market]) -> None:
    reg = LabRegistry()
    doc = validate(Soup(), basket, CFG, registry=reg, settings=FAST, now=NOW)
    items = {i["key"]: i for i in doc["items"]}
    assert doc["configs_tried"] == 40 and reg.trial_count("test_soup", "D1") == 40
    assert items["dsr"]["level"] == "red" or items["pbo"]["level"] == "red"
    assert doc["metrics"]["pbo"] > 0.2
    assert doc["status"] == "experimental" and doc["verdict"]["level"] == "bad"
    assert reg.approvals("test_soup")[0].status is ApprovalStatus.EXPERIMENTAL


def test_turtle_on_a_basket_gets_a_fully_explained_report_card(basket: list[Market], tmp_path: Path) -> None:
    reg = LabRegistry()
    store = StatusStore(tmp_path / "status.json", managed={"s1_turtle"})
    doc = validate(TurtleBreakout(), basket, CFG, registry=reg, settings=ValidationSettings(seeds=30),
                   related=[Market(silver(), walk(9, 25.0))], status=store, now=NOW)  # fmt: skip
    assert [i["n"] for i in doc["items"]] == list(range(1, 14))
    assert all(i["level"] in ("green", "amber", "red") and len(i["text"]) > 20 for i in doc["items"])
    assert doc["status"] in ("experimental", "paper", "approved") and doc["verdict"]["text"]
    assert doc["windows"] and all(w["test_from"] < w["test_to"] for w in doc["windows"])
    assert doc["holdout_from"] > doc["windows"][-1]["test_from"]
    assert doc["metrics"]["expect"]["haircut"] == 0.5  # a published strategy: expect half
    # no paper trades yet: whatever the history says, it is not live-approved
    assert doc["status"] != "approved" and not store.live_allowed("s1_turtle")
    assert reg.trial_count("s1_turtle", "D1") == 16
    j, h = save(doc, tmp_path)
    page = h.read_text(encoding="utf-8")
    assert all(i["title"] in page for i in doc["items"]) and "Walk-forward windows" in page
    assert json.loads(j.read_text(encoding="utf-8"))["fingerprint"] == doc["fingerprint"]
    small = summary(json.loads(j.read_text(encoding="utf-8")))
    assert small["numbers"]["trials"] == 16 and small["report"].endswith(".html")
    assert to_html(doc).startswith("<!doctype html>")


def test_the_holdout_is_locked_after_one_look(basket: list[Market]) -> None:
    reg = LabRegistry()
    one = ValidationSettings(seeds=0, check_lookahead=False, optimise=False)
    first = validate(TurtleBreakout(), basket, CFG, registry=reg, settings=one, now=NOW)
    again = validate(TurtleBreakout(), basket, CFG, registry=reg, settings=one, now=NOW)
    assert first["items"][1] == again["items"][1]  # the same test again: same honest answer
    assert first["holdout_from"] == again["holdout_from"]
    tweaked = validate(TurtleBreakout(stop_atr=3.0), basket, CFG, registry=reg, settings=one, now=NOW)
    hold = tweaked["items"][1]
    assert hold["level"] == "red" and "already used" in hold["text"]
    assert tweaked["holdout_from"] == first["holdout_from"]  # the boundary did not move
    assert tweaked["status"] == "experimental"


def test_paper_trading_item() -> None:
    oos = np.array([2.0, -1.0, -1.0, 1.5, -1.0, 0.5] * 20)
    st = ValidationSettings()
    assert _paper_item([], oos, NOW, st).level == "amber"
    few = [PaperTrade(NOW - timedelta(days=3), 10.0, 10.0)] * 5
    assert "15 more trades" in _paper_item(few, oos, NOW, st).text
    fine = [PaperTrade(NOW - timedelta(days=40 - i), 5.0 if i % 2 else -4.0, 10.0) for i in range(20)]
    assert _paper_item(fine, oos, NOW, st).level == "green"
    awful = [PaperTrade(NOW - timedelta(days=40 - i), -10.0, 10.0) for i in range(20)]
    assert _paper_item(awful, oos, NOW, st).level == "red"


# ---------------------------------------------------------------- registry and gate


def test_trials_are_logged_by_every_backtest_and_counted_once(basket: list[Market]) -> None:
    reg = LabRegistry()
    backtest(TurtleBreakout(), basket[:1], CFG, seeds=0, check_lookahead=False, registry=reg)
    backtest(TurtleBreakout(), basket[:1], CFG, seeds=0, check_lookahead=False, registry=reg)
    assert reg.trial_count("s1_turtle", "D1") == 1 and reg.trials("s1_turtle", "D1")[0]["runs"] == 2
    backtest(TurtleBreakout(stop_atr=3.0), basket[:1], CFG, seeds=0, check_lookahead=False, registry=reg)
    assert reg.trial_count("s1_turtle", "D1") == 2


def test_the_cli_cannot_skip_the_trial_registry(basket: list[Market], tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    monkeypatch.setenv("TC_HOME", str(tmp_path / "home"))

    async def fake_load(*_: Any) -> list[Market]:
        return basket[:1]

    monkeypatch.setattr(cli, "load", fake_load)
    cli.main(
        ["--strategy", "s1", "--symbols", "XAUUSD", "--from", "2017", "--seeds", "0", "--out", str(tmp_path)]
    )
    reg = LabRegistry(tmp_path / "home" / "lab.db")
    assert reg.trial_count("s1_turtle", "D1") == 1
    reg.close()
    cli.main(["--strategy", "s1", "--symbols", "XAUUSD", "--from", "2017", "--seeds", "0", "--out", str(tmp_path),
              "--validate", "--no-related"])  # fmt: skip
    reg = LabRegistry(tmp_path / "home" / "lab.db")
    assert reg.trial_count("s1_turtle", "D1") == 17 and reg.approvals("s1_turtle")
    reg.close()
    with pytest.raises(SystemExit):  # there is no flag to turn the registry off
        cli.main(["--strategy", "s1", "--no-registry"])
    assert list(tmp_path.glob("validation-s1_turtle-D1-*.html"))


def test_status_store_gates_live_trading_per_market(tmp_path: Path) -> None:
    p = tmp_path / "status.json"
    p.write_text(json.dumps({"s1_turtle": "paper"}), encoding="utf-8")  # the T12 file format still loads
    store = StatusStore(p, managed={"s1_turtle"})
    assert store.get("s1_turtle") is Status.PAPER
    with pytest.raises(PermissionError):
        store.set("s1_turtle", Status.APPROVED, by="user")
    store.set("s1_turtle", Status.APPROVED, by="validation_lab", markets=["XAUUSD.m"])
    again = StatusStore(p, managed={"s1_turtle"})
    assert again.live_allowed("s1_turtle", "XAUUSD.m") and again.live_allowed("s1_turtle", "XAUUSD")
    assert not again.live_allowed("s1_turtle", "EURUSD")


def _approval(reg: LabRegistry, oos_r: list[float], expected_dd: float = 6.0) -> Approval:
    a = Approval(strategy="s1_turtle", version="1", symbols=["XAUUSD"], timeframe="D1", cost_profile="x",
                 status=ApprovalStatus.APPROVED, params={}, validated_at=NOW - timedelta(days=60),
                 expires=NOW - timedelta(days=60) + REVALIDATE_AFTER,
                 metrics={"oos_r": oos_r, "expected_drawdown_r": expected_dd})  # fmt: skip
    reg.save_approval(a)
    return a


def _journal_trades(journal: TradeJournal, rs: list[float], venue: str = "live") -> None:
    for i, r in enumerate(rs):
        t = NOW - timedelta(days=50 - i)
        journal.record_trade(TradeRecord(position_id=f"p{i}", symbol="XAUUSD.m", side=Side.BUY, strategy="s1_turtle",
                                         opened_at=t - timedelta(hours=5), closed_at=t, lots=Decimal("0.1"),
                                         entry=Decimal(2000), exit=Decimal(2001), planned_risk=Decimal(100),
                                         gross=Decimal(str(r * 100)), net=Decimal(str(r * 100)),
                                         tags={"venue": venue}))  # fmt: skip


def test_auto_downgrade_fires_on_a_simulated_live_drawdown(tmp_path: Path) -> None:
    reg = LabRegistry()
    store = StatusStore(tmp_path / "status.json", managed={"s1_turtle"})
    oos = [2.0, -1.0, -1.0, 1.5, -1.0, 0.5, 3.0, -1.0] * 20
    a = _approval(reg, oos)
    sync_status(reg, store, "s1_turtle", NOW)
    assert store.live_allowed("s1_turtle", "XAUUSD.m")
    journal = TradeJournal(tmp_path / "state.db")
    sent: list[Any] = []
    notifier = Notifier(senders=[lambda n: sent.append(n) or True])
    monitor = ApprovalMonitor(reg, store, journal, notifier)
    _journal_trades(journal, [1.0, -1.0, 2.0, -1.0])  # normal results
    _journal_trades(journal, [-1.0] * 30, venue="paper")  # paper trades do not count against a live approval
    assert monitor.check(NOW) == []
    _journal_trades(journal, [-1.0] * 14)  # a losing streak far beyond the simulations (overwrites p0..p13)
    out = monitor.check(NOW)
    assert len(out) == 1 and out[0][0] == a.key and "drawdown" in out[0][1]
    assert reg.approval(a.key).status is ApprovalStatus.PAPER  # type: ignore[union-attr]
    assert not store.live_allowed("s1_turtle", "XAUUSD.m") and store.get("s1_turtle") is Status.PAPER
    assert sent and sent[0].kind is Kind.STRATEGY_PAUSED and sent[0].urgent


def test_monitor_checks_average_result_and_expiry() -> None:
    reg = LabRegistry()
    a = _approval(reg, [2.0, -1.0, 1.0, -0.5] * 30, expected_dd=50.0)
    lagging = [PaperTrade(NOW, -10.0 if i % 3 else 12.0, 100.0) for i in range(40)]  # small, steady bleed
    assert breach(a, lagging) is not None and "average" in (breach(a, lagging) or "")
    assert breach(a, lagging[:10]) is None  # too few trades to judge the average
    store = StatusStore(None, managed={"s1_turtle"})
    monitor = ApprovalMonitor(reg, store, TradeJournal())
    out = monitor.check(a.expires + timedelta(days=1))
    assert out and "six months" in out[0][1]
