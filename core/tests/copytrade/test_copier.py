"""T19: the copier against a scripted trader account. Everything fills on the paper broker."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from app.connectors.base import InMemoryBarSource
from app.connectors.errors import ConnectionLost
from app.connectors.paper import PaperBroker, PaperConfig
from app.copytrade.copier import RETRY, Copier, Copy, CopyError, recent, view
from app.copytrade.intake import ConnectorSource, Snapshot, SourceChanged
from app.copytrade.models import TraderHistory, TraderTrade
from app.copytrade.sizing import CopySettings, NotCopied, SizeMode, copy_lots, part_to_close
from app.domain import (
    AccountState,
    Bar,
    Position,
    RiskSettings,
    Side,
    StaticFxConverter,
    SymbolSpec,
    Timeframe,
)
from app.execution import ExecutionEngine, PermissionStore
from app.risk import RiskLedger, RiskManager
from tests.copytrade import traders as t
from tests.factories import eurusd, flat_bar, xauusd

NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)  # Tuesday
CARD: dict[str, Any] = {
    "id": "0123456789ab", "name": "Trader", "verdict": "Copy", "reasons": ["Steady."], "metrics": {"avg_hold_hours": 8.0},
    "copy": {"share": 0.2},
}  # fmt: skip


def account(equity: str = "10000", name: str = "srv:1", currency: str = "USD") -> AccountState:
    return AccountState(
        account_id=name, currency=currency, balance=D(equity), equity=D(equity), margin_used=D(0), as_of=NOW
    )


class FakeTrader:
    """A trader's account the test opens and closes positions on."""

    def __init__(self) -> None:
        self.acct = account()
        self.open: dict[str, Position] = {}
        self.specs: dict[str, SymbolSpec] = {"EURUSD": eurusd(), "XAUUSD.m": xauusd()}
        self.fail = False
        self.confirms = False
        self.closes: dict[str, D] = {}
        self.history: TraderHistory | None = None

    @property
    def confirms_closes(self) -> bool:
        return self.confirms

    async def read(self) -> Snapshot:
        if self.fail:
            raise ConnectionLost("terminal closed")
        return Snapshot(self.acct, [p.model_copy() for p in self.open.values()])

    async def spec(self, symbol: str) -> SymbolSpec | None:
        return self.specs.get(symbol)

    async def closed_at(self, position_id: str) -> D | None:
        return self.closes.get(position_id)

    async def record(self) -> TraderHistory | None:
        return self.history


class Rig:
    def __init__(self, tmp: Path, **risk: Any) -> None:
        self.now, self.tmp = NOW, tmp
        bars = InMemoryBarSource()
        for s, px, half in (
            ("EURUSD", D("1.08"), D("0.0005")),
            ("XAUUSD.m", D("2400"), D("2")),
        ):  # ATR 0.0010 and 4
            bars.add(s, Timeframe.H1, [
                Bar(ts_open=NOW - timedelta(hours=k), ts_close=NOW - timedelta(hours=k - 1), open=px, high=px + half, low=px - half, close=px)
                for k in range(60, 0, -1)])  # fmt: skip
        self.paper = PaperBroker([eurusd(), xauusd()], PaperConfig(starting_balance=D(100_000), default_spread_points={"EURUSD": 10}),
                                 bars=bars)  # fmt: skip
        led = RiskLedger()
        led.state.settings = (
            RiskSettings(**risk) if risk else RiskSettings(max_trades_per_day=50, max_open_positions=20)
        )
        self.engine = ExecutionEngine(live=None, paper=self.paper, risk=RiskManager(led), permissions=PermissionStore("a"),
                                      data_dir=tmp, clock=lambda: self.now)  # fmt: skip
        self.trader = FakeTrader()
        self.copier = self.new_copier()
        self.price("EURUSD", "1.08000")
        self.price("XAUUSD.m", "2400.00")

    def new_copier(self) -> Copier:
        return Copier(self.engine, self.tmp / "copying", lambda: self.trader)

    def price(self, symbol: str, px: str) -> None:
        self.paper.feed_bar(symbol, flat_bar(self.now - timedelta(minutes=1), px))

    def tick(self, seconds: float = 60, eur: str | None = None) -> None:
        self.now += timedelta(seconds=seconds)
        last = {s: str(q.bid) for s, q in self.paper.state.prices.items()}
        for s, px in last.items():
            self.paper.feed_bar(s, Bar(ts_open=self.now - timedelta(milliseconds=1), ts_close=self.now,
                                       **dict.fromkeys(("open", "high", "low", "close"), D(eur if eur and s == "EURUSD" else px))))  # fmt: skip

    def opens(self, key: str, lots: str = "1", side: Side = Side.BUY, price: str = "1.08010", stop: str | None = "1.07800",
              symbol: str = "EURUSD", age: float = 1, **kw: Any) -> Position:  # fmt: skip
        p = Position(id=key, symbol=symbol, side=side, lots=D(lots), open_price=D(price), open_time=self.now - timedelta(seconds=age),
                     stop_loss=None if stop is None else D(stop), **kw)  # fmt: skip
        self.trader.open[key] = p
        return p

    async def start(self, **kw: Any) -> Copy:
        await self.paper.connect()
        return await self.copier.start(CARD, CopySettings(**({"allocation": D("0.10")} | kw)))

    async def held(self) -> list[Position]:
        return await self.paper.positions()


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def last(c: Copy, kind: str) -> str:
    return next(e.text for e in reversed(c.events) if e.kind == kind)


# ---------------------------------------------------------------- sizes


def lots(**kw: Any) -> tuple[D, str]:
    base: dict[str, Any] = {
        "src_lots": D(1), "src_spec": eurusd(), "src_equity": D(10_000), "src_ccy": "USD", "dst_spec": eurusd(),
        "allocated": D(1000), "ccy": "USD", "entry": D("1.08"), "stop": D("1.078"), "own_stop": True, "limit": D(10_000),
    }  # fmt: skip
    s = kw.pop("settings", {})
    return copy_lots(CopySettings(**s), **(base | kw))


def test_equity_ratio_rounds_down_and_never_up_to_the_minimum() -> None:
    assert lots(src_lots=D("1.99")) == (D("0.19"), "")
    assert lots(src_lots=D("1.99"), settings={"multiplier": D(2)})[0] == D("0.39")
    with pytest.raises(NotCopied, match=r"0\.0090 lots, below the smallest size"):
        lots(src_lots=D("0.09"))


def test_contract_sizes_and_cent_accounts_are_converted() -> None:
    small = xauusd(
        contract_size=D(1), tick_value=D("0.01")
    )  # 1 oz a lot, against 100 oz at the trader's broker
    gold: dict[str, Any] = {"src_spec": xauusd(), "entry": D(2400), "stop": D(2390)}
    assert lots(**gold, dst_spec=xauusd())[0] == D("0.10")
    assert lots(**gold, dst_spec=small)[0] == D("10.00")
    cent = eurusd(tick_value=D("0.01"))  # a cent account: one lot moves 100 times less money
    assert lots(src_lots=D(50), src_spec=cent)[0] == D("0.05")


def test_other_currency_needs_a_rate() -> None:
    fx = StaticFxConverter({("EUR", "USD"): D("1.25")})
    assert lots(src_ccy="EUR", src_equity=D(8000), fx=fx)[0] == D("0.10")
    with pytest.raises(NotCopied, match="exchange rate between EUR and USD"):
        lots(src_ccy="EUR")


def test_fixed_and_risk_sizes_and_the_users_own_limit() -> None:
    assert lots(settings={"mode": SizeMode.FIXED, "fixed_lots": D("0.03")})[0] == D("0.03")
    risk = {"mode": SizeMode.RISK, "risk": D("0.02")}  # 2% of 1,000 at 20 pips = $20 / $200 a lot
    assert lots(settings=risk)[0] == D("0.10")
    assert lots(settings=risk, own_stop=False, src_lots=D("0.5"))[0] == D("0.05")  # no stop: equity ratio
    got, note = lots(src_lots=D(80), limit=D(100))  # a tiny account with huge leverage
    assert got == D("0.50") and "stay inside your risk limit" in note
    with pytest.raises(NotCopied, match="smallest size would risk more"):
        lots(limit=D(1))


def test_settings_cannot_go_past_the_caps() -> None:
    for bad in ({"allocation": D("0.21")}, {"multiplier": D(3)}, {"risk": D("0.05")}):
        with pytest.raises(ValueError, match="less than or equal"):
            CopySettings(**bad)


def test_partial_closes_do_not_drift() -> None:
    s, left = eurusd(), D("0.10")
    for now, expect in (("0.7", "0.07"), ("0.69", "0.07"), ("0.35", "0.04"), ("0.01", "0.01")):
        left -= part_to_close(D("0.10"), left, D(1), D(now), s)
        assert left == D(expect)
    assert part_to_close(D("0.01"), D("0.01"), D(1), D("0.5"), s) == 0  # cannot be split


# ---------------------------------------------------------------- following


async def test_copies_a_new_trade_with_its_stop_size_and_slippage(rig: Rig) -> None:
    c = await rig.start()
    rig.opens("1", lots="2", take_profit=D("1.09000"))
    await rig.copier.poll(c)
    (p,) = await rig.held()
    assert (p.lots, p.stop_loss, p.take_profit, p.open_price) == (
        D("2.00"),
        D("1.07800"),
        D("1.09000"),
        D("1.08010"),
    )
    assert c.copied == 1 and c.slippage == 0 and rig.engine.orders[p.client_order_id].paper
    rig.tick(eur="1.08020")
    rig.opens("2", lots="1", price="1.08010")  # we pay 1.08030: 2 pips worse on 1 lot
    await rig.copier.poll(c)
    assert c.slippage == D("20.00000") and c.events[-1].cost == D("20.00")
    await rig.copier.poll(c)
    assert len(await rig.held()) == 2  # looked at again, not copied again


async def test_trades_from_before_are_left_out_unless_asked(rig: Rig) -> None:
    rig.opens("old", age=7200)
    c = await rig.start()
    await rig.copier.poll(c)
    assert await rig.held() == [] and c.skipped == 0
    await rig.copier.stop(c.id, close=True)
    c = await rig.start(copy_existing=True)
    await rig.copier.poll(c)
    assert len(await rig.held()) == 1


async def test_late_or_run_away_prices_are_skipped_once_with_the_reason(rig: Rig) -> None:
    c = await rig.start()
    rig.opens("late", age=45)
    rig.opens("away", price="1.07970")  # we would pay 4 pips more; the limit is 0.3 x 10 pips
    rig.opens("better", price="1.08100", side=Side.BUY)  # cheaper for us: fine
    await rig.copier.poll(c)
    texts = [e.text for e in c.events if e.kind == "skipped"]
    assert any("opened 45 seconds ago" in x for x in texts) and any("moved too far" in x for x in texts)
    assert len(await rig.held()) == 1
    rig.trader.open["late"].open_time = rig.now
    await rig.copier.poll(c)
    assert c.skipped == 2 and len(await rig.held()) == 1


async def test_a_trade_without_a_stop_gets_ours(rig: Rig) -> None:
    c = await rig.start()
    rig.opens("1", stop=None)
    await rig.copier.poll(c)
    (p,) = await rig.held()
    assert p.stop_loss is not None and abs(p.stop_loss - D("1.07810")) <= D(
        "0.00002"
    )  # 2 x ATR(14) of 10 pips
    assert "the trader has no stop, so ours is at" in last(c, "copied")


async def test_partial_close_30_percent_then_the_rest(rig: Rig) -> None:
    c = await rig.start()
    p = rig.opens("1", lots="1.5")
    await rig.copier.poll(c)
    assert (await rig.held())[0].lots == D("1.50")
    p.lots = D("1.05")  # the trader closed 30%
    rig.tick(eur="1.08110")
    await rig.copier.poll(c)
    await rig.copier.poll(c)
    assert (await rig.held())[0].lots == D("1.05")
    rig.trader.open.clear()
    rig.tick(eur="1.08210")
    for _ in range(2):
        await rig.copier.poll(c)
    assert await rig.held() == [] and c.links == []
    # 10 pips on 0.45 lots and 20 pips on 1.05 lots
    assert c.realised == c.result == c.shadow == D("45") + D("210")


async def test_small_partials_round_down(rig: Rig) -> None:
    c = await rig.start()
    p = rig.opens("1", lots="0.05")
    await rig.copier.poll(c)
    p.lots = D("0.035")
    await rig.copier.poll(c)
    assert (await rig.held())[0].lots == D("0.04")  # 30% of 0.05 is 0.015: 0.01 is closed


async def test_stop_follows_only_closer_and_target_follows(rig: Rig) -> None:
    c = await rig.start()
    p = rig.opens("1")
    await rig.copier.poll(c)
    p.stop_loss, p.take_profit = D("1.07900"), D("1.08900")
    await rig.copier.poll(c)
    (mine,) = await rig.held()
    assert (mine.stop_loss, mine.take_profit) == (D("1.07900"), D("1.08900"))
    p.stop_loss = D("1.07000")
    for _ in range(3):
        await rig.copier.poll(c)
    assert (await rig.held())[0].stop_loss == D("1.07900")
    assert sum("further away" in e.text for e in c.events) == 1


async def test_own_stop_first_then_the_trader_closes(rig: Rig) -> None:
    c = await rig.start()
    p = rig.opens("1", stop=None)
    await rig.copier.poll(c)
    rig.tick(eur="1.07700")
    await rig.copier.poll(c)
    assert await rig.held() == [] and "own stop" in last(c, "closed") and len(c.links) == 1
    assert c.result < -200
    rig.trader.open.clear()
    rig.trader.closes[p.id] = D("1.08210")
    await rig.copier.poll(c)
    assert c.links == [] and c.shadow == D(200)  # the trader held on and won 20 pips: shown, not hidden


async def test_adding_to_a_trade_is_not_copied(rig: Rig) -> None:
    c = await rig.start()
    p = rig.opens("1", lots="1")
    await rig.copier.poll(c)
    p.lots = D(2)
    await rig.copier.poll(c)
    assert (await rig.held())[0].lots == D(1) and "bigger" in last(c, "skipped")
    p.lots = D(1)  # half of what is there now
    await rig.copier.poll(c)
    assert (await rig.held())[0].lots == D("0.50")


# ---------------------------------------------------------------- when reading fails


async def test_a_failed_read_or_another_account_never_closes_anything(rig: Rig) -> None:
    c = await rig.start()
    rig.opens("1")
    await rig.copier.poll(c)
    rig.trader.fail = True
    await rig.copier.poll(c)
    assert len(await rig.held()) == 1 and "cannot be read" in rig.copier.trouble[c.id]
    rig.trader.fail = False
    mine, rig.trader.acct, rig.trader.open = rig.trader.open, account(name="srv:2"), {}
    for _ in range(15):
        await rig.copier.poll(c)
    assert len(await rig.held()) == 1 and "another account" in rig.copier.trouble[c.id]
    rig.trader.acct, rig.trader.open = account(), mine
    await rig.copier.poll(c)
    assert len(await rig.held()) == 1 and c.id not in rig.copier.trouble


async def test_a_vanished_trade_needs_proof(rig: Rig) -> None:
    rig.trader.confirms = True
    c = await rig.start()
    p = rig.opens("1")
    await rig.copier.poll(c)
    rig.trader.open = {}
    for _ in range(9):  # the terminal is reconnecting: an empty list, and no closing deal in the history
        await rig.copier.poll(c)
    assert len(await rig.held()) == 1
    rig.trader.open = {p.id: p}
    await rig.copier.poll(c)
    rig.trader.open, rig.trader.closes = {}, {p.id: D("1.08050")}
    await rig.copier.poll(c)
    assert await rig.held() == []


async def test_the_connector_source_notices_a_switch(rig: Rig) -> None:
    await rig.paper.connect()
    src = ConnectorSource(rig.paper)
    assert (await src.read()).positions == [] and await src.record() is None and not src.confirms_closes
    names = iter(["srv:1", "srv:2"])

    async def switching() -> AccountState:
        return account(name=next(names))

    rig.paper.account = switching  # type: ignore[method-assign]
    with pytest.raises(SourceChanged):
        await src.read()


async def test_restart_continues_and_never_enters_twice(rig: Rig) -> None:
    c = await rig.start()
    rig.opens("1")
    await rig.copier.poll(c)
    # as if the app had died between sending and writing down the answer
    c.links[0].dst, c.links[0].order, c.copied = "", "", 0
    rig.copier._save(c)
    again = rig.new_copier()
    c = again.copies[c.id]
    await again.poll(c)
    assert len(await rig.held()) == 1 and c.copied == 1 and c.links[0].dst
    # and as if it had died before sending: not sent later, the price is old by then
    rig.opens("2")
    c.links.append(c.links[0].model_copy(update={"key": "2", "dst": "", "order": "", "sent": rig.now}))
    await again.poll(c)
    rig.tick(RETRY.total_seconds() + 1)
    await again.poll(c)
    assert len(await rig.held()) == 1 and "never reached" in last(c, "skipped")


# ---------------------------------------------------------------- limits


async def test_the_risk_manager_cannot_be_bypassed(rig: Rig) -> None:
    c = await rig.start()
    seen: list[Any] = []
    real = rig.engine.risk.evaluate
    rig.engine.risk.evaluate = lambda req, ctx: (seen.append(req), real(req, ctx))[1]  # type: ignore[method-assign]
    rig.engine.risk.ledger.state.kill_switch = True
    rig.opens("1")
    await rig.copier.poll(c)
    assert len(seen) == 1 and await rig.held() == [] and "kill switch" in last(c, "skipped")
    rig.engine.risk.ledger.state.kill_switch = False
    (rig.tmp / "STOP").touch()
    rig.opens("2")
    await rig.copier.poll(c)
    assert await rig.held() == [] and "STOP file" in last(c, "skipped")
    (rig.tmp / "STOP").unlink()
    rig.opens("3", lots="80")  # huge leverage: cut to the user's 0.5% limit
    await rig.copier.poll(c)
    (p,) = await rig.held()
    assert (
        p.lots < 3
        and (p.open_price - D("1.078")) * 100_000 * p.lots <= 500
        and "made smaller" in last(c, "copied")
    )
    rig.tick(eur="1.07950")
    rig.opens("4", price="1.07960")  # adding to a loser: the averaging-down rule
    await rig.copier.poll(c)
    assert len(await rig.held()) == 1 and "averaging down" in last(c, "skipped")


async def test_copies_go_to_paper_even_in_auto_mode(rig: Rig) -> None:
    class Live:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError("the real account was touched")

    rig.engine.permissions.set_account_mode(
        rig.engine.permissions.state.account.AUTO, rig.now, typed_phrase="I understand the risks"
    )
    rig.engine.live = Live()  # type: ignore[assignment]
    c = await rig.start()
    rig.opens("1")
    await rig.copier.poll(c)
    assert len(await rig.held()) == 1


async def test_loss_limit_stops_and_closes(rig: Rig) -> None:
    c = await rig.start(allocation=D("0.02"))  # $2,000 set aside: stop at $300
    rig.opens("1", lots="20", stop="1.07900")
    rig.opens("2", symbol="XAUUSD.m", price="2400", stop="2390", lots="2")
    await rig.copier.poll(c)
    assert len(await rig.held()) == 2
    rig.tick(eur="1.07925")
    await rig.copier.poll(c)
    assert c.status == "stopped" and "your limit is 15%" in c.reason
    assert await rig.held() == [] and c.links == [] and c.result == c.realised
    rig.opens("3")
    await rig.copier.poll(c)
    assert await rig.held() == []


async def test_stopping_by_hand_can_leave_trades_open(rig: Rig) -> None:
    c = await rig.start()
    rig.opens("1")
    await rig.copier.poll(c)
    await rig.copier.stop(c.id, close=False)
    rig.trader.open.clear()
    for _ in range(3):
        await rig.copier.poll(c)
    assert len(await rig.held()) == 1
    with pytest.raises(CopyError, match="let its trades close"):
        await rig.copier.remove(c.id)
    await rig.copier.stop(c.id, close=True)
    assert await rig.held() == []
    await rig.copier.remove(c.id)
    assert rig.new_copier().copies == {}


async def test_closed_market_is_retried(rig: Rig) -> None:
    c = await rig.start()
    rig.opens("1")
    await rig.copier.poll(c)
    rig.now = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)  # Saturday
    rig.paper.state.now = rig.now
    c = await rig.copier.stop(c.id, close=True)
    assert len(c.links) == 1 and len(await rig.held()) == 1
    rig.now = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
    rig.tick()
    await rig.copier.poll(c)
    assert c.links == [] and await rig.held() == []


async def test_who_may_be_copied(rig: Rig) -> None:
    await rig.paper.connect()
    with pytest.raises(CopyError, match="rated Avoid"):
        await rig.copier.start(CARD | {"verdict": "Avoid"}, CopySettings(), accept_unproven=True)
    with pytest.raises(CopyError, match="not proven"):
        await rig.copier.start(CARD | {"verdict": "Watch"}, CopySettings())
    with pytest.raises(CopyError, match="switched to another account"):
        await rig.copier.start(CARD, CopySettings(), account="other")
    a = await rig.copier.start(
        CARD | {"metrics": {"avg_hold_hours": 0.05}}, CopySettings(allocation=D("0.2"))
    )
    assert "less than 5 minutes" in a.warnings[0]
    with pytest.raises(CopyError, match="already copy"):
        await rig.copier.start(CARD, CopySettings())
    rig.trader.acct = account(name="srv:2")
    await rig.copier.start(CARD, CopySettings(allocation=D("0.2")))
    rig.trader.acct = account(name="srv:3")
    with pytest.raises(CopyError, match="together may use 40%"):
        await rig.copier.start(CARD, CopySettings())


# ---------------------------------------------------------------- danger watch


async def test_a_trader_who_switches_to_a_grid_is_paused(rig: Rig) -> None:
    c = await rig.start()
    good = t.steady(t.Market())
    shift = rig.now - timedelta(days=40) - good.closed[-1].closed  # type: ignore[operator]
    old = [
        x.model_copy(update={"opened": x.opened + shift, "closed": x.closed + shift if x.closed else None})
        for x in good.trades
    ]
    flows = [f.model_copy(update={"time": f.time + shift}) for f in good.flows]
    fresh = [TraderTrade(id=f"n{k}", symbol="EURUSD", side=1 if k % 2 else -1, lots=0.1, opened=rig.now - timedelta(days=20 - k),
                         closed=rig.now - timedelta(days=20 - k, hours=-5), open_price=1.08, close_price=1.081, profit=10 if k % 3 else -10, stop=1.07)
             for k in range(18)]  # fmt: skip
    rig.trader.history = good.model_copy(update={"trades": old + fresh, "flows": flows})
    await rig.copier.watch(c)
    assert c.status == "active" and "None found" in c.watch_text
    ladder = []
    for k in range(9):
        rig.tick(600)
        px = 1.08 - 0.001 * k
        ladder.append(
            TraderTrade(
                id=f"g{k}",
                symbol="EURUSD",
                side=1,
                lots=0.1,
                opened=rig.now,
                closed=None,
                open_price=px,
                close_price=1.071,
                profit=0,
            )
        )
        rig.opens(f"g{k}", price=f"{px:.5f}", stop=None, age=99)
        await rig.copier.poll(c)
    rig.trader.history = good.model_copy(update={"trades": old + fresh + ladder, "flows": flows})
    assert rig.copier.watch_due(c)  # several trades at once: checked within minutes, not tomorrow
    await rig.copier.watch(c)
    assert c.status == "paused" and "grid" in c.reason
    assert "copy_danger" in rig.engine.audit.names()  # type: ignore[attr-defined]
    rig.opens("new", side=Side.SELL, price="1.08000", stop="1.08200")
    await rig.copier.poll(c)
    assert await rig.held() == []
    await rig.copier.resume(c.id)
    assert rig.copier.watch_due(c)  # resuming checks again at once


def test_recent_part_keeps_the_balance() -> None:
    h = t.steady(t.Market())
    cut = h.trades[50].opened
    part = recent(h, cut)
    assert part is not None and len(part.trades) == len(h.trades) - 50
    assert part.start_balance == pytest.approx(10_000 + sum(x.net for x in h.trades[:50]))
    assert recent(h, h.trades[-1].opened + timedelta(days=1)) is None


# ---------------------------------------------------------------- replay


async def test_replay_of_a_recorded_history(tmp_path: Path) -> None:
    """Two months of a made-up trader, hour by hour. Every trade is either copied at the expected size or skipped
    with a reason, entries cost exactly the spread, and the copy ends where the trader's own prices say it should."""
    m = t.Market(months=2)
    h = t.steady(m)
    rig = Rig(tmp_path, max_trades_per_day=50, max_losses_per_day=50, cooldown_after_losses=50, step_down_after_losses=50,
              weekly_loss_lock=D("0.5"), daily_loss_lock=D("0.1"))  # fmt: skip
    broker = rig.paper
    bars = [Bar(ts_open=ts, ts_close=ts + timedelta(hours=1), **{k: D(f"{v[i]:.5f}") for k, v in
                (("open", m.o), ("high", m.h), ("low", m.lo), ("close", m.c))}) for i, ts in enumerate(m.t)]  # fmt: skip
    broker.state.now = None
    broker.state.prices.clear()
    broker._bars.add("EURUSD", Timeframe.H1, bars)
    rig.now = m.t[0]
    broker.mark("EURUSD", bars[0].open, bars[0].open + D("0.00010"), rig.now)
    c = await rig.start()
    late = {x.id for k, x in enumerate(h.trades) if k % 10 == 4}  # some trades are seen too late
    equity = 10_000.0
    for i, b in enumerate(bars):
        ts = m.t[i]
        rig.now = ts
        broker.mark("EURUSD", b.open, b.open + D("0.00010"), ts)
        rig.trader.open = {
            x.id: Position(id=x.id, symbol="EURUSD", side=Side.BUY if x.side > 0 else Side.SELL, lots=D(str(x.lots)), open_price=D(f"{x.open_price:.5f}"),
                           open_time=x.opened - timedelta(minutes=5 if x.id in late else 0), stop_loss=D(f"{x.stop:.5f}"))
            for x in h.trades if x.opened <= ts and (x.closed is None or x.closed > ts)}  # fmt: skip
        rig.trader.closes = {
            x.id: D(f"{x.close_price:.5f}") for x in h.trades if x.closed is not None and x.closed <= ts
        }
        equity = 10_000 + sum(x.net for x in h.trades if x.closed is not None and x.closed <= ts)
        rig.trader.acct = account(f"{equity:.2f}")
        await rig.copier.poll(c)
        broker.feed_bar("EURUSD", b.model_copy(update={"spread": D("0.00010")}))
    assert c.copied + c.skipped == len(h.trades) and c.skipped == len(late) and c.copied > 20
    copied = [e for e in c.events if e.kind == "copied"]
    assert all(
        float(x.split()[1]) == pytest.approx(0.1, abs=0.011) for x in (e.text for e in copied)
    )  # 10,000 follows 10,000
    for e in copied:  # buys pay the spread; sells get the trader's own price
        assert e.our_price is not None and e.trader_price is not None
        assert e.our_price - e.trader_price == (D("0.00010") if e.text.startswith("Bought") else 0)
    buys = sum(e.text.startswith("Bought") for e in copied)
    assert float(c.slippage) == pytest.approx(buys * 1.0, rel=0.1)
    # what separates the two results: one spread (about $1) per trade, the overnight swaps and prices inside the hour
    assert abs(float(c.realised - c.shadow)) < 12 * c.copied
    shown = view(c)
    assert shown["copied"] == c.copied and shown["events"][0]["at"] >= shown["events"][-1]["at"]


async def test_the_loop_survives_errors(rig: Rig) -> None:
    c = await rig.start()
    rig.opens("1")
    boom = [True]
    real = rig.trader.read

    async def read() -> Snapshot:
        if boom:
            boom.pop()
            raise RuntimeError("unexpected")
        return await real()

    rig.trader.read = read  # type: ignore[method-assign]
    job = asyncio.create_task(rig.copier.run(interval=0.01))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if c.copied:
            break
    job.cancel()
    assert c.copied == 1 and c.id not in rig.copier.trouble
