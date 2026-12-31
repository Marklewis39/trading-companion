"""T26: the go-live checklist, the demo-account test, shadow mode, phone alerts and the strategy runner."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app import broker_test
from app.api.alerts import AlertError, PhoneAlerts, message
from app.api.setup import Onboarding
from app.api.vault import CredentialKind, MemoryBackend, Vault
from app.autopilot import Autopilot, Job, JobError
from app.domain import AutonomyLevel, RiskSettings, Side, Timeframe
from app.execution import OVERRIDE_PHRASE, AutoLockedError, ExecutionEngine, OrderState, PermissionStore
from app.execution.shadow import ShadowLog
from app.golive import GoLive, attach, broker_of, daily_lock_works
from app.journal import TradeJournal
from app.journal.notify import Kind, Notification, Sender
from app.journal.trades import TradeRecord
from app.lab.registry import Approval, ApprovalStatus, LabRegistry
from app.risk import RiskLedger, RiskManager, TradeRequest
from app.strategies import REGISTRY, Strategy
from app.strategies.status import StatusStore
from tests.connectors.fake_mt5 import FakeMt5
from tests.connectors.test_mt5_connector import make as mt5
from tests.execution.test_execution import QUOTE_TIME, Clock, broker, buy_eur, engine

NOW = QUOTE_TIME


async def no_wait(_: float) -> None:
    return None


# ---------------------------------------------------------------- the checklist


class World:
    def __init__(self, tmp: Path, *, real: bool = False) -> None:
        self.clock = Clock(NOW)
        self.live = broker()
        self.live.is_real, self.live.is_demo = real, not real  # type: ignore[attr-defined]
        self.lab = LabRegistry(tmp / "lab.db")
        self.journal = TradeJournal(tmp / "state.db")
        self.perms = PermissionStore("a")
        self.perms.set_account_mode(AutonomyLevel.PAPER, NOW)
        self.engine = ExecutionEngine(live=self.live, paper=broker(), risk=RiskManager(RiskLedger()), permissions=self.perms,
                                      data_dir=tmp, clock=self.clock, journal=self.journal)  # fmt: skip
        self.phone = False
        self.path = tmp / "golive.json"
        self.list = self.fresh()

    def fresh(self, account: str = "HFM-Demo3:1") -> GoLive:
        g = GoLive(self.engine, lambda: self.lab, self.path, account, self.clock, phone=lambda: self.phone)
        attach(self.engine, g)
        return g

    def done(self) -> set[str]:
        return {i.id for i in self.list.items() if i.done}

    def approve(self) -> None:
        self.lab.save_approval(Approval(strategy="s1_turtle", version="1", symbols=["EURUSD"], timeframe="D1", cost_profile="x",
                                        status=ApprovalStatus.APPROVED,
                params={},
                expires=self.clock.t + timedelta(days=140), validated_at=self.clock.t - timedelta(days=40),
                                        metrics={"oos_r": [1.0, -1.0, 2.0, -1.0, 1.5, -1.0, 2.0, -1.0] * 10,
                                                 "expected_drawdown_r": 6.0}))  # fmt: skip

    def practise(self, n: int, r: float, start: int = 0) -> None:
        for i in range(start, start + n):
            at = self.clock.t - timedelta(days=20) + timedelta(hours=i)
            net = Decimal(str(r if i % 2 else -1)) * 10
            self.journal.record_trade(TradeRecord(
                position_id=f"p{i}", symbol="EURUSD", side=Side.BUY, strategy="s1_turtle", lots=Decimal("0.1"), opened_at=at,
                closed_at=at + timedelta(minutes=30), entry=Decimal("1.08"), exit=Decimal("1.081"), gross=net, net=net,
                planned_risk=Decimal(10), tags={"venue": "paper"}))  # fmt: skip

    def everything(self) -> None:
        self.approve()
        self.perms.state.paper_started = NOW - timedelta(days=31)
        self.practise(12, 1.5)
        self.list.demo_test_passed()
        self.list.kill_switch_used({"closed": ["1"], "failed": {}})
        self.list.limits_reviewed()
        self.phone = True


def test_auto_with_real_money_waits_for_the_whole_list(tmp_path: Path) -> None:
    """Acceptance: auto mode stays locked until items 1-6 are done, and the typed phrase does not help."""
    w = World(tmp_path, real=False)
    w.everything()
    assert w.list.missing() == []
    w.live.is_real, w.live.is_demo = True, False  # type: ignore[attr-defined]
    w.perms.set_account_mode(AutonomyLevel.AUTO, NOW)
    assert w.perms.effective(None) is AutonomyLevel.AUTO

    for undo in ("phone", "limits"):
        if undo == "phone":
            w.phone = False
        else:
            w.phone = True
            w.engine.risk.ledger.state.settings = RiskSettings(risk_per_trade=Decimal("0.009"))
        assert w.perms.effective(None) is AutonomyLevel.APPROVE, "one open item is enough to lock Auto again"
        with pytest.raises(AutoLockedError, match="no way around"):
            w.perms.set_account_mode(AutonomyLevel.AUTO, NOW, typed_phrase=OVERRIDE_PHRASE)


def test_a_demo_unlock_does_not_carry_over_to_a_real_account(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.perms.set_account_mode(AutonomyLevel.AUTO, NOW, typed_phrase=OVERRIDE_PHRASE)
    assert w.perms.effective(None) is AutonomyLevel.AUTO
    w.live.is_real = True  # type: ignore[attr-defined]
    assert w.perms.effective(None) is AutonomyLevel.APPROVE and not w.perms.auto_unlocked(NOW)


async def test_fast_candles_stay_in_the_practice_account_until_allowed(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.perms.set_account_mode(AutonomyLevel.APPROVE, NOW)
    allowed = False
    w.engine.fast_trading_ok = lambda: allowed
    req = TradeRequest(
        symbol="EURUSD", side=Side.BUY, stop=Decimal("1.0750"), target=Decimal("1.0900"), strategy_id="mine"
    )
    m15 = await w.engine.submit(req, timeframe=Timeframe.M15)
    assert m15.paper and "experienced users" in " ".join(m15.warnings)
    h1 = await w.engine.submit(req, timeframe=Timeframe.H1)
    assert not h1.paper
    allowed = True
    assert not (await w.engine.submit(req, timeframe=Timeframe.M15)).paper


async def test_the_demo_switch_reaches_demo_accounts_and_never_real_money(tmp_path: Path) -> None:
    w = World(tmp_path)
    e = w.engine
    await w.live.connect()
    await e.paper.connect()
    e.strategy_status = StatusStore(managed=["mine"])
    e.fast_trading_ok = lambda: False
    w.perms.set_account_mode(AutonomyLevel.APPROVE, NOW)
    req = TradeRequest(
        symbol="EURUSD",
        side=Side.BUY,
        stop=Decimal("1.0750"),
        target=Decimal("1.0900"),
        strategy_id="mine",
        lots=Decimal("0.02"),
    )
    assert (await e.submit(req, timeframe=Timeframe.M15)).paper, "off by default"
    e.demo_strategies = lambda: True
    waiting = await e.submit(req, timeframe=Timeframe.M15)
    assert not waiting.paper and waiting.demo_only and waiting.state is OrderState.AWAITING_APPROVAL

    w.live.is_real, w.live.is_demo = True, False  # type: ignore[attr-defined]  # another login in the terminal
    late = await e.approve(waiting.client_order_id)
    assert late.state is OrderState.REJECTED and "demo account only" in late.reasons[0], late.reasons
    assert (await e.submit(req, timeframe=Timeframe.M15)).paper
    assert await w.live.positions() == []

    w.live.is_real, w.live.is_demo = False, True  # type: ignore[attr-defined]
    done = await e.approve((await e.submit(req, timeframe=Timeframe.M15)).client_order_id)
    assert done.state is OrderState.FILLED and len(await w.live.positions()) == 1, done.reasons
    w.live.is_demo = False  # type: ignore[attr-defined]  # a contest account is no demo account either
    assert (await e.submit(req, timeframe=Timeframe.M15)).paper


def test_practice_and_the_connected_account_are_counted_apart(tmp_path: Path) -> None:
    """Going from 10,000 in practice to a demo account with 500 must not look like a 95% loss."""
    path = tmp_path / "ledger.sqlite"
    led = RiskLedger(path, per_account=True)
    with led.book("paper"):
        led.roll(NOW, Decimal(10_000))
        led.on_trade_closed(Decimal(-50), NOW)
    with led.book("HFM-Demo:1"):
        led.roll(NOW, Decimal(500))
        assert led.drawdown_pct(Decimal(500)) == 0 and led.state.losses_today == 0
        led.set_kill_switch(True)  # the kill switch and the limits are the same for both
        led.halt("test")
    with led.book("paper"):
        assert led.state.kill_switch and not led.state.halted
        assert led.state.losses_today == 1 and led.state.peak_equity == 10_000
        led.set_kill_switch(False)
    led = RiskLedger(path, per_account=True)
    assert led.state.losses_today == 1
    with led.book("HFM-Demo:1"):
        assert led.state.halted and led.state.peak_equity == 500 and not led.state.kill_switch


def test_fast_trading_needs_experience_and_30_days() -> None:
    ob = Onboarding(experience="experienced")
    assert ob.fast_trading_ok(NOW - timedelta(days=30), NOW)
    assert not ob.fast_trading_ok(NOW - timedelta(days=29), NOW) and not ob.fast_trading_ok(None, NOW)
    assert not Onboarding(experience="some").fast_trading_ok(NOW - timedelta(days=90), NOW)


def test_every_item_needs_its_own_evidence(tmp_path: Path) -> None:
    w = World(tmp_path)
    assert w.done() == set() and len(w.list.items()) == 6
    w.approve()
    assert w.done() == {"approved"}
    w.perms.state.paper_started = NOW - timedelta(days=29)
    w.practise(12, 1.5)
    assert "paper" not in w.done(), "29 days"
    w.perms.state.paper_started = NOW - timedelta(days=30)
    assert "paper" in w.done()
    w.list.kill_switch_used({"closed": [], "failed": {}})
    w.list.kill_switch_used({"closed": ["1"], "failed": {"2": "no answer"}})
    assert "kill_switch" not in w.done(), "it has to close something, and nothing may fail"
    w.list.kill_switch_used({"closed": ["1"], "failed": {}})
    w.list.demo_test_passed()
    w.list.limits_reviewed()
    assert w.done() == {"approved", "paper", "kill_switch", "demo_test", "limits"}
    assert w.fresh("HFM-Live9:77").items()[2].done, "the same broker's real server"
    assert not w.fresh("Other-Live:5").items()[2].done, "another broker has to be tested itself"


def test_practice_results_outside_the_range_do_not_count(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.approve()
    w.perms.state.paper_started = NOW - timedelta(days=60)
    w.practise(9, 1.5)
    assert "paper" not in w.done(), "too few trades"
    w.practise(40, -1, start=9)
    item = next(i for i in w.list.items() if i.id == "paper")
    assert not item.done and "drawdown" in item.detail


def test_the_kill_switch_on_a_real_account_is_not_a_test(tmp_path: Path) -> None:
    w = World(tmp_path, real=True)
    w.list.kill_switch_used({"closed": ["1"], "failed": {}})
    assert "kill_switch" not in w.done()


def test_unreadable_evidence_is_no_evidence(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.list.demo_test_passed()
    w.path.write_text("{broken", encoding="utf-8")
    assert not w.fresh().items()[2].done
    assert broker_of("HFM-Demo3:1") == broker_of("HFM-Live:2") == "HFM"


async def test_daily_lock_check_uses_the_users_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    b = broker()
    await b.connect()
    spec = next(s for s in await b.list_symbols() if s.symbol == "EURUSD")
    q = await b.quote("EURUSD")
    assert daily_lock_works(RiskSettings(), spec, q)
    monkeypatch.setattr(RiskLedger, "day_pnl_pct", lambda *_: Decimal(0))
    assert not daily_lock_works(RiskSettings(), spec, q), "a broken lock must be noticed"


async def test_first_real_trades_are_small(tmp_path: Path) -> None:
    w = World(tmp_path, real=True)
    await w.live.connect()
    await w.engine.paper.connect()
    w.perms.set_account_mode(AutonomyLevel.APPROVE, NOW)
    w.engine.risk.ledger.state.settings = RiskSettings(risk_per_trade=Decimal("0.01"))
    small = await w.engine.submit(buy_eur())
    for i in range(20):
        w.journal.record_trade(TradeRecord(position_id=f"r{i}", symbol="EURUSD", side=Side.BUY, lots=Decimal("0.1"), opened_at=NOW,
                                           closed_at=NOW, entry=Decimal(1), exit=Decimal(1), gross=Decimal(1), net=Decimal(1),
                                           tags={"real": "yes"}))  # fmt: skip
    normal = await w.engine.submit(buy_eur())
    paper = await w.engine.submit(buy_eur(), force_paper=True)
    assert small.state is OrderState.AWAITING_APPROVAL, small.reasons
    assert normal.intent.lots >= small.intent.lots * 3 and paper.intent.lots >= small.intent.lots * 3


# ---------------------------------------------------------------- the test on a demo account


@pytest.mark.parametrize("hedging", [True, False])
async def test_broker_test_passes_and_leaves_nothing_behind(hedging: bool) -> None:
    fake = FakeMt5(hedging=hedging)
    c = mt5(fake)
    await c.connect()
    steps = await broker_test.run(c, "EURUSD", sleep=no_wait)
    assert len(steps) == 8 and not fake.positions and not fake.orders


async def test_broker_test_refuses_real_money_before_sending_anything() -> None:
    fake = FakeMt5(trade_mode=2)
    c = mt5(fake)
    await c.connect()
    with pytest.raises(broker_test.BrokerTestError, match="demo"):
        await broker_test.run(c, "EURUSD", sleep=no_wait)
    assert fake.requests == []


async def test_broker_test_cleans_up_when_a_step_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeMt5()
    c = mt5(fake)
    await c.connect()

    async def refuse(*_: Any, **__: Any) -> Any:
        from app.domain import ErrorCode, OrderAck, OrderStatus

        return OrderAck(
            client_order_id="x",
            status=OrderStatus.REJECTED,
            error=ErrorCode.INVALID_STOPS,
            message="too close",
        )

    monkeypatch.setattr(c, "modify", refuse)
    with pytest.raises(broker_test.BrokerTestError, match="too close"):
        await broker_test.run(c, "EURUSD", sleep=no_wait)
    assert not fake.positions


# ---------------------------------------------------------------- shadow mode


async def test_shadow_asks_the_real_account_without_sending(tmp_path: Path) -> None:
    fake = FakeMt5(trade_mode=2)  # real money: the bot may only look
    real = mt5(fake)
    await real.connect()
    q = await real.quote("EURUSD")
    shadow = ShadowLog(tmp_path / "shadow.sqlite", sleep=no_wait)
    e = await engine(tmp_path, live=real, clock=Clock(QUOTE_TIME))
    e.shadow = shadow
    o = await e.submit(buy_eur(), force_paper=True)
    assert o.state is OrderState.FILLED
    await asyncio.gather(*shadow._jobs)
    assert fake.requests == [] and len(fake.checked) == 1
    rep = shadow.report()
    assert rep["trades"] == 1 and rep["refused"] == 0
    assert rep["average_worse_r"] == pytest.approx(
        float((q.ask - (o.fill_price or 0)) / ((o.fill_price or 0) - Decimal("1.078")))
    )
    fake.check_code = 10019
    for p in await e.paper.positions():
        await e.paper.close(p.id)
    await e.submit(buy_eur(), force_paper=True)
    await asyncio.gather(*shadow._jobs)
    rep = shadow.report()
    assert rep["trades"] == 2 and rep["refused"] == 1 and "margin" in rep["reasons"][0].lower()


# ---------------------------------------------------------------- phone alerts


class Phone:
    def __init__(self) -> None:
        self.got: list[Notification] = []
        self.links: list[str] = []
        self.works = True

    def make(self, urls: list[str]) -> Sender:
        self.links = urls

        def send(n: Notification) -> bool:
            if self.works:
                self.got.append(n)
            return self.works

        return send


def phone_alerts(tmp: Path, clock: Clock) -> tuple[PhoneAlerts, Phone, Vault]:
    vault, phone = Vault(MemoryBackend(), tmp / "v.db"), Phone()
    return PhoneAlerts(vault, tmp / "alerts.json", clock, make=phone.make), phone, vault


async def test_a_code_proves_that_messages_arrive(tmp_path: Path) -> None:
    clock = Clock(NOW)
    a, phone, vault = phone_alerts(tmp_path, clock)
    with pytest.raises(AlertError, match="Add a channel"):
        await a.send_code()
    ref = vault.store(CredentialKind.NOTIFY_URL, "phone", "ntfy://a-long-secret-topic")
    phone.works = False
    with pytest.raises(AlertError, match="could not be sent"):
        await a.send_code()
    phone.works = True
    await a.send_code()
    code = phone.got[-1].body.split("code is ")[1][:6]
    assert not a.confirm("000000" if code != "000000" else "111111") and not a.confirmed
    assert a.confirm(code) and a.confirmed
    assert "secret" not in (tmp_path / "alerts.json").read_text(encoding="utf-8") and "secret" not in str(
        a.view()
    )
    assert PhoneAlerts(vault, tmp_path / "alerts.json", clock, make=phone.make).confirmed
    vault.store(CredentialKind.NOTIFY_URL, "other", "ntfy://another-topic")
    assert not a.confirmed, "a new channel has to be proved as well"
    vault.delete(ref.id)
    await a.send_code()
    clock.t += timedelta(minutes=11)
    with pytest.raises(AlertError, match="no longer valid"):
        a.confirm("123456")


async def test_codes_cannot_be_guessed(tmp_path: Path) -> None:
    a, phone, vault = phone_alerts(tmp_path, Clock(NOW))
    vault.store(CredentialKind.NOTIFY_URL, "phone", "ntfy://a-long-secret-topic")
    await a.send_code()
    code = phone.got[-1].body.split("code is ")[1][:6]
    for _ in range(5):
        assert not a.confirm("x" * 6)
    with pytest.raises(AlertError):
        a.confirm(code)


def test_messages_hold_no_account_details() -> None:
    secret = {
        "symbol": "XAUUSD",
        "account": "12345678",
        "balance": "4321.50",
        "net": "-12.40",
        "price": "2400",
    }
    for event in (
        "approval_requested",
        "order_filled",
        "position_closed_by_platform",
        "auto_paused",
        "kill_switch",
    ):
        m = message(event, secret)
        assert m is not None and "12345678" not in str(m) and "4321" not in str(m)
    assert message("order_created", secret) is None
    paused = message(
        "strategy_paused", {"strategy": "s1_turtle", "reason": "drawdown is larger than expected"}
    )
    assert paused is not None and paused[0] is Kind.STRATEGY_PAUSED and "drawdown" in paused[2]


async def test_quiet_hours_hold_small_things_and_the_review_comes_once(tmp_path: Path) -> None:
    clock = Clock(datetime(2026, 12, 11, 21, 0, tzinfo=UTC))  # Saturday 00:00 in Nairobi
    a, phone, vault = phone_alerts(tmp_path, clock)
    vault.store(CredentialKind.NOTIFY_URL, "phone", "ntfy://a-long-secret-topic")
    a.set_quiet("22:00", "07:00", "Africa/Nairobi")

    def settle() -> list[Kind]:
        a._pool.submit(lambda: None).result()
        kinds = [n.kind for n in phone.got]
        phone.got.clear()
        return kinds

    a.event("order_filled", {"symbol": "XAUUSD"})
    a.event("kill_switch", {})
    assert settle() == [Kind.KILL_SWITCH] and a.view()["held"] == 1
    clock.t = datetime(2026, 12, 12, 5, 30, tzinfo=UTC)  # 08:30 in Nairobi
    a.tick()
    a.tick()
    assert settle() == [Kind.REPORT, Kind.REPORT], "what was held back, and one weekly review"
    with pytest.raises(AlertError):
        a.set_quiet("late", None, "UTC")
    with pytest.raises(AlertError):
        a.set_quiet(None, None, "Nowhere/City")


# ---------------------------------------------------------------- strategies that run by themselves


class Script(Strategy):
    """Says what the test tells it to, on the last candle."""

    id = "test_script"
    name = "Script"
    description = "test"
    asset_classes = frozenset({"metal"})
    timeframes = frozenset({"M15"})
    say = "buy"

    def on_bar(self, ctx: Any) -> list[Any]:
        from app.strategies.base import Rationale

        if ctx.t != ctx.f.n - 1 or self.say == "nothing":
            return []
        why = Rationale()
        if self.say == "exit":
            return [self.exit(ctx, why)]
        a = ctx.atr
        return [
            self.entry(ctx, 1, stop=ctx.close - 2 * a, targets=[ctx.close + 4 * a], why=why, confidence=0.9)
        ]


@pytest.fixture
def pilot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Autopilot:
    from app.api.devserver import build, touch_prices

    monkeypatch.setitem(REGISTRY, "test_script", Script)
    Script.say = "buy"
    at = datetime(2026, 12, 8, 10, 0, 10, tzinfo=UTC)
    core, _ = build(tmp_path, at=at)
    asyncio.run(core.engine.paper.connect())
    touch_prices(core.engine.paper, at)  # type: ignore[arg-type]
    assert core.plans is not None and core.autopilot is not None
    core.engine.permissions.set_account_mode(AutonomyLevel.PAPER, at)
    monkeypatch.setattr(core.plans, "probabilities", lambda f, spec, sigs, rec, **_: (sigs, rec))
    return core.autopilot


async def test_a_strategy_trades_once_per_candle_and_closes_on_its_exit(pilot: Autopilot) -> None:
    job = await pilot.add("test_script", "XAUUSD", Timeframe.M15)
    e = pilot.plans.engine
    (o,) = await pilot.step(job)
    assert o.state is OrderState.FILLED and o.paper, o.reasons
    assert o.timeframe is Timeframe.M15 and o.strategy_id == "test_script" and o.intent.stop_loss is not None
    assert await pilot.step(job) == [], "the same candle is never traded twice"
    pilot.seen.clear()
    assert await pilot.step(job) == [], "one trade at a time"
    assert "still has a trade" in pilot.last[job.key]
    Script.say = "exit"
    pilot.seen.clear()

    class Open(Script):  # the exit rule only speaks while its trade runs
        def on_bar(self, ctx: Any) -> list[Any]:
            from app.strategies.base import Rationale

            if ctx.t == ctx.f.n - 2:
                a = ctx.atr
                return [
                    self.entry(
                        ctx,
                        1,
                        stop=ctx.close - 50 * a,
                        targets=[ctx.close + 50 * a],
                        why=Rationale(),
                        confidence=0.9,
                    )
                ]
            return [self.exit(ctx, Rationale())] if ctx.t == ctx.f.n - 1 and ctx.trade is not None else []

    REGISTRY["test_script"] = Open
    await pilot.step(job)
    assert await e.paper.positions() == [] and "exit rule" in pilot.last[job.key]


@pytest.mark.parametrize("asleep", [False, True])
async def test_an_exit_missed_while_the_app_was_off_is_made_up(
    pilot: Autopilot, monkeypatch: pytest.MonkeyPatch, asleep: bool
) -> None:
    from app.api.devserver import touch_prices
    from app.strategies.base import Rationale

    job = await pilot.add("test_script", "XAUUSD", Timeframe.M15)
    e = pilot.plans.engine
    (o,) = await pilot.step(job)
    ten = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)

    class Missed(Script):  # in at 09:30, out at 09:45; then a new signal at 10:00
        def on_bar(self, ctx: Any) -> list[Any]:
            back = ctx.f.n - 1 - ctx.t
            if back == 1 and ctx.trade is not None:
                return [self.exit(ctx, Rationale())]
            a = ctx.atr
            stop, target = ctx.close - 50 * a, ctx.close + 50 * a
            entry = self.entry(ctx, 1, stop=stop, targets=[target], why=Rationale(), confidence=0.9)
            return [entry] if back in (0, 2) else []

    monkeypatch.setitem(REGISTRY, "test_script", Missed)
    late = ten + timedelta(minutes=4)
    for clocked in (pilot.plans, e):
        monkeypatch.setattr(clocked, "clock", lambda: late)
    monkeypatch.setattr(pilot, "_opened", lambda _c, _s, closed, _n: asyncio.sleep(0, closed))
    touch_prices(e.paper, late)  # type: ignore[arg-type]

    def again() -> None:
        pilot.seen.clear()
        if asleep:  # the app ran on, but the PC slept through the candles
            pilot.seen[job.key] = ten - timedelta(minutes=30)

    again()
    assert await pilot.step(job) == []
    assert len(await e.paper.positions()) == 1, "a trade whose own exit has not come stays open"
    o.signal_bar_close = ten - timedelta(minutes=30)
    again()
    assert await pilot.step(job) == [], "a late signal is still never traded"
    assert await e.paper.positions() == [] and "exit rule" in pilot.last[job.key]


async def test_an_old_candle_is_never_traded(pilot: Autopilot, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api.devserver import touch_prices

    job = await pilot.add("test_script", "XAUUSD", Timeframe.M15)
    late = datetime(2026, 12, 8, 10, 4, tzinfo=UTC)
    pilot.plans.clock = lambda: late
    assert await pilot.step(job) == [] and "Waiting for the next price" in pilot.last[job.key]
    conn, _ = pilot.plans.conn()
    get_bars = conn.get_bars

    async def with_minutes(symbol: str, tf: Timeframe, a: datetime, b: datetime) -> list[Any]:
        if tf is not Timeframe.M1:
            return await get_bars(symbol, tf, a, b)
        (m,) = (await get_bars(symbol, Timeframe.M15, a - timedelta(minutes=15), a))[-1:]
        return [m.model_copy(update={"ts_open": a, "ts_close": a + timedelta(minutes=1)})]

    monkeypatch.setattr(conn, "get_bars", with_minutes)  # it traded straight after the candle
    touch_prices(pilot.plans.engine.paper, late)  # type: ignore[arg-type]
    assert await pilot.step(job) == [] and "before the bot was watching" in pilot.last[job.key]


async def test_an_mt5_candle_is_acted_on_at_the_first_price_after_it(
    pilot: Autopilot, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from app.connectors.mt5 import Mt5Connector

    job = await pilot.add("test_script", "XAUUSD", Timeframe.M15)
    paper = pilot.plans.engine.paper
    soon = datetime(2026, 12, 8, 10, 0, 0, 400_000, tzinfo=UTC)
    for clocked in (pilot.plans, pilot.plans.engine):
        monkeypatch.setattr(clocked, "clock", lambda: soon)
    seen = {"at": soon - timedelta(seconds=1)}
    quote = paper.quote

    async def priced(symbol: str) -> Any:
        return (await quote(symbol)).model_copy(update={"ts": seen["at"]})

    monkeypatch.setattr(paper, "quote", priced)
    monkeypatch.setattr(paper, "bar_grace", Mt5Connector.bar_grace, raising=False)
    assert await pilot.step(job) == [], "the candle's last price is not a price after it"
    seen["at"] = soon
    monkeypatch.delattr(paper, "bar_grace")
    assert await pilot.step(job) == [], "other platforms may still be writing the candle"
    monkeypatch.setattr(paper, "bar_grace", Mt5Connector.bar_grace, raising=False)
    (o,) = await pilot.step(job)
    assert o.state is OrderState.FILLED, o.reasons
    assert "order done" in caplog.text and "waited 0.4" in caplog.text


async def test_the_first_candle_after_a_start_only_warms_up(
    pilot: Autopilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api.devserver import touch_prices

    thought = []

    class Counts(Script):
        def on_bar(self, ctx: Any) -> list[Any]:
            thought.append(ctx.t)
            return super().on_bar(ctx)

    monkeypatch.setitem(REGISTRY, "test_script", Counts)
    job = await pilot.add("test_script", "XAUUSD", Timeframe.M15)
    late = datetime(2026, 12, 8, 10, 4, tzinfo=UTC)
    pilot.plans.clock = lambda: late
    conn, _ = pilot.plans.conn()
    monkeypatch.setattr(pilot, "_opened", lambda _c, _s, closed, _n: asyncio.sleep(0, closed))
    touch_prices(pilot.plans.engine.paper, late)  # type: ignore[arg-type]
    assert await pilot.step(job) == [] and thought, "the rules ran once"
    assert "before the bot was watching" in pilot.last[job.key] and await conn.positions() == []

    async def never(*_: Any) -> Any:
        raise AssertionError("nothing is read while the next candle is still open")

    monkeypatch.setattr(pilot.plans, "resolve", never)
    assert await pilot.step(job) == []


async def test_the_pc_stays_awake_only_while_a_strategy_runs(
    pilot: Autopilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[bool] = []
    monkeypatch.setattr("app.autopilot.stay_awake", calls.append)

    async def turn() -> None:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(pilot.run(interval=60), 0.05)

    await turn()
    pilot.jobs = [Job("test_script", "XAUUSD", Timeframe.M15)]
    await turn()
    assert calls == [False, True]


async def test_every_check_of_a_strategy_is_in_the_log_once(
    pilot: Autopilot, caplog: pytest.LogCaptureFixture
) -> None:
    job = await pilot.add("test_script", "XAUUSD", Timeframe.M15)
    Script.say = "nothing"

    async def look() -> None:
        while caplog.text.count("no signal") == 0:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.2)  # several more rounds on the same candle

    running = asyncio.create_task(pilot.run(interval=0.01))
    try:
        await asyncio.wait_for(look(), 60)
    finally:
        running.cancel()
    assert caplog.text.count(f"{job.key}: 08 Dec 10:00 UTC: no signal.") == 1


async def test_a_signal_at_the_daily_close_waits_for_the_market_to_open(
    pilot: Autopilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Indices stop trading for an hour exactly when their daily candle ends, and for two days on a Friday."""
    from app.api.devserver import touch_prices

    job = await pilot.add("test_script", "XAUUSD", Timeframe.M15)
    paper = pilot.plans.engine.paper
    reopen = datetime(2026, 12, 8, 12, 0, 5, tzinfo=UTC)
    conn, _ = pilot.plans.conn()
    get_bars = conn.get_bars

    async def shut(symbol: str, tf: Timeframe, a: datetime, b: datetime) -> list[Any]:
        ten = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
        return [] if tf is Timeframe.M1 else await get_bars(symbol, tf, a, min(b, ten))

    monkeypatch.setattr(conn, "get_bars", shut)
    for clocked in (pilot.plans, pilot.plans.engine):
        monkeypatch.setattr(clocked, "clock", lambda: reopen)
    assert await pilot.step(job) == [] and "Waiting for the next price" in pilot.last[job.key]
    touch_prices(paper, reopen)  # type: ignore[arg-type]
    (o,) = await pilot.step(job)
    assert o.state is OrderState.FILLED, o.reasons
    assert o.signal_bar_close == datetime(2026, 12, 8, 10, 0, tzinfo=UTC) and o.tradable_from is not None


async def test_unapproved_strategies_stay_in_practice_even_in_auto(pilot: Autopilot) -> None:
    e = pilot.plans.engine
    assert e.strategy_status is not None
    e.strategy_status.managed.add("test_script")
    live = e.paper
    e.live = live
    e.permissions.set_account_mode(AutonomyLevel.AUTO, pilot.plans.clock(), typed_phrase=OVERRIDE_PHRASE)
    job = await pilot.add("test_script", "XAUUSD", Timeframe.M15)
    (o,) = await pilot.step(job)
    assert o.paper and any("not approved" in w for w in o.warnings)
    assert pilot.view()["demo"] == {"on": False, "available": False, "mode": "auto"}
    e.orders.clear()
    pilot.seen.clear()
    live.is_demo = True  # type: ignore[attr-defined]
    e.risk.news = None  # no calendar in this test
    e.demo_strategies = lambda: True
    (o,) = await pilot.step(job)
    assert not o.paper and o.demo_only and o.state is OrderState.FILLED, o.reasons


async def test_a_market_the_broker_switched_off_is_refused(
    pilot: Autopilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn, _ = pilot.plans.conn()
    specs = [s.model_copy(update={"tradable": False}) for s in await conn.list_symbols()]

    async def listed() -> list[Any]:
        return specs

    monkeypatch.setattr(conn, "list_symbols", listed)
    with pytest.raises(JobError, match="no new trades on XAUUSD"):
        await pilot.add("test_script", "XAUUSD", Timeframe.M15)
    assert not pilot.jobs


async def test_jobs_are_checked_kept_and_removed(pilot: Autopilot) -> None:
    with pytest.raises(JobError, match="not made for"):
        await pilot.add("test_script", "EURUSD", Timeframe.M15)
    with pytest.raises(JobError, match="cannot run"):
        await pilot.add("no_such", "XAUUSD", Timeframe.M15)
    job = await pilot.add("test_script", "XAUUSD", Timeframe.M15)
    again = Autopilot(pilot.plans, pilot.path)
    assert again.jobs == [Job("test_script", "XAUUSD", Timeframe.M15)]
    assert again.view()["running"][0]["approved"] is False
    assert again.remove(job.key) and not again.remove(job.key)
    assert Autopilot(pilot.plans, pilot.path).jobs == []


async def test_a_signal_below_breakeven_is_not_traded(
    pilot: Autopilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    def skip(_f: Any, _spec: Any, sigs: list[Any], rec: Any, **_: Any) -> Any:
        return [s.model_copy(update={"skip_reason": "below breakeven"}) for s in sigs], rec

    monkeypatch.setattr(pilot.plans, "probabilities", skip)
    job = await pilot.add("test_script", "XAUUSD", Timeframe.M15)
    store = pilot.plans.engine.strategy_status
    assert store is not None
    monkeypatch.setattr(store, "live_allowed", lambda *_: True)
    assert await pilot.step(job) == [] and "chance of winning" in pilot.last[job.key]
    monkeypatch.setattr(store, "live_allowed", lambda *_: False)  # only practising: the signal is measured
    pilot.seen.clear()
    (o,) = await pilot.step(job)
    assert o.paper and o.state is OrderState.FILLED
