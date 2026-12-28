from __future__ import annotations

import contextlib
import random
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.connectors.errors import ConnectionLost
from app.connectors.paper import PaperBroker, PaperConfig
from app.domain import (
    AccountState,
    AutonomyLevel,
    ErrorCode,
    OrderAck,
    OrderIntent,
    OrderStatus,
    Position,
    Quote,
    RiskSettings,
    Side,
)
from app.execution import (
    OVERRIDE_PHRASE,
    AuditTrail,
    AutoLockedError,
    BarState,
    ExecutionEngine,
    IllegalTransition,
    ManagedOrder,
    ManagementRules,
    OrderState,
    PermissionStore,
    Trail,
    manage,
    pre_send_audit,
)
from app.execution.management import Action
from app.risk import Correlations, RiskLedger, RiskManager, TradeRequest
from tests.factories import eurusd, flat_bar, xauusd

TUE = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
QUOTE_TIME = TUE + timedelta(minutes=1)  # flat 1-minute bar closes here


class Clock:
    def __init__(self, t: datetime) -> None:
        self.t = t

    def __call__(self) -> datetime:
        return self.t


def broker(price: str = "1.08000") -> PaperBroker:
    b = PaperBroker([eurusd(), xauusd()], PaperConfig(default_spread_points={"EURUSD": 10, "XAUUSD.m": 20}))
    b.feed_bar("EURUSD", flat_bar(TUE, price))
    b.feed_bar("XAUUSD.m", flat_bar(TUE, "2400.00"))
    return b


def risk(**settings: Any) -> RiskManager:
    led = RiskLedger()
    led.state.settings = RiskSettings(**settings) if settings else RiskSettings()
    return RiskManager(led)


async def engine(tmp_path: Path, mode: AutonomyLevel = AutonomyLevel.PAPER, *, live: Any = None, paper: Any = None,
                 rm: RiskManager | None = None, clock: Clock | None = None) -> ExecutionEngine:  # fmt: skip
    clock = clock or Clock(QUOTE_TIME)
    perms = PermissionStore("acct")
    if mode is AutonomyLevel.AUTO:
        perms.set_account_mode(AutonomyLevel.AUTO, clock(), typed_phrase=OVERRIDE_PHRASE)
    else:
        perms.set_account_mode(mode, clock())
    paper = paper or broker()
    await paper.connect()
    if live is not None:
        await live.connect()
    return ExecutionEngine(
        live=live, paper=paper, risk=rm or risk(), permissions=perms, data_dir=tmp_path, clock=clock
    )


def buy_eur(**kw: Any) -> TradeRequest:
    return TradeRequest(
        symbol="EURUSD", side=Side.BUY, stop=Decimal("1.07800"), target=Decimal("1.08400"), **kw
    )


# ---------------------------------------------------------------- modes


async def test_paper_mode_fills_on_the_paper_broker_with_a_stop(tmp_path: Path) -> None:
    e = await engine(tmp_path)
    o = await e.submit(buy_eur())
    assert o.state is OrderState.FILLED and o.paper
    (p,) = await e.paper.positions()
    assert p.stop_loss == Decimal("1.07800") and p.client_order_id == o.client_order_id
    assert isinstance(e.audit, AuditTrail) and "order_filled" in e.audit.names()


async def test_suggest_mode_sends_nothing(tmp_path: Path) -> None:
    live = broker()
    e = await engine(tmp_path, AutonomyLevel.SUGGEST, live=live)
    o = await e.submit(buy_eur())
    assert o.state is OrderState.SUGGESTED and await live.positions() == []


async def test_approve_mode_waits_then_sends(tmp_path: Path) -> None:
    live = broker()
    e = await engine(tmp_path, AutonomyLevel.APPROVE, live=live)
    o = await e.submit(buy_eur(atr=Decimal("0.00100")))
    assert o.state is OrderState.AWAITING_APPROVAL and await live.positions() == []
    o = await e.approve(o.client_order_id)
    assert o.state is OrderState.FILLED and len(await live.positions()) == 1


async def test_approval_expires_after_120_seconds(tmp_path: Path) -> None:
    clock = Clock(QUOTE_TIME)
    e = await engine(tmp_path, AutonomyLevel.APPROVE, live=broker(), clock=clock)
    a = await e.submit(buy_eur())
    b = await e.submit(buy_eur())
    clock.t += timedelta(seconds=121)
    assert e.expire_approvals() == [a.client_order_id, b.client_order_id]
    with pytest.raises(ValueError, match="expired"):
        await e.approve(a.client_order_id)


async def test_approval_cancelled_when_price_drifts(tmp_path: Path) -> None:
    live = broker()
    e = await engine(tmp_path, AutonomyLevel.APPROVE, live=live)
    o = await e.submit(buy_eur(atr=Decimal("0.00100")))
    live.feed_bar("EURUSD", flat_bar(TUE + timedelta(minutes=1), "1.08040"))  # +0.4 ATR
    e.clock = Clock(TUE + timedelta(minutes=2))  # type: ignore[assignment]
    o = await e.approve(o.client_order_id)
    assert o.state is OrderState.EXPIRED and "price moved" in o.history[-1].note
    assert await live.positions() == []


def test_auto_mode_is_locked_until_earned(tmp_path: Path) -> None:
    p = PermissionStore("a", tmp_path / "perm.sqlite")
    p.set_account_mode(AutonomyLevel.PAPER, TUE)
    with pytest.raises(AutoLockedError, match="30 days"):
        p.set_account_mode(AutonomyLevel.AUTO, TUE + timedelta(days=5))
    with pytest.raises(AutoLockedError):
        p.set_account_mode(AutonomyLevel.AUTO, TUE + timedelta(days=5), typed_phrase="i understand")
    with pytest.raises(AutoLockedError, match="outside the range"):
        p.set_account_mode(AutonomyLevel.AUTO, TUE + timedelta(days=31))
    p.set_paper_inside_band(True)
    p.set_account_mode(AutonomyLevel.AUTO, TUE + timedelta(days=31))
    assert PermissionStore("a", tmp_path / "perm.sqlite").effective(None) is AutonomyLevel.AUTO
    q = PermissionStore("b")
    q.set_account_mode(AutonomyLevel.AUTO, TUE, typed_phrase=OVERRIDE_PHRASE)
    assert q.effective(None) is AutonomyLevel.AUTO


def test_strategy_modes_never_exceed_the_account() -> None:
    p = PermissionStore("a")
    p.set_account_mode(AutonomyLevel.APPROVE, TUE)
    p.set_strategy_mode("S8", AutonomyLevel.SUGGEST)
    p.set_strategy_mode("S1", AutonomyLevel.AUTO)
    assert p.effective("S8") is AutonomyLevel.SUGGEST
    assert p.effective("S1") is AutonomyLevel.APPROVE
    assert p.effective(None) is AutonomyLevel.APPROVE
    p.set_account_mode(AutonomyLevel.AUTO, TUE, typed_phrase=OVERRIDE_PHRASE)
    p.pause_auto("mismatch")
    assert p.effective("S1") is AutonomyLevel.APPROVE


async def test_risk_rejection_never_sends(tmp_path: Path) -> None:
    e = await engine(tmp_path)
    o = await e.submit(TradeRequest(symbol="EURUSD", side=Side.BUY, stop=None))
    assert o.state is OrderState.REJECTED and "stop loss" in o.reasons[0] and await e.paper.positions() == []


# ---------------------------------------------------------------- emergency files


async def test_stop_file_blocks_new_entries(tmp_path: Path) -> None:
    e = await engine(tmp_path)
    (tmp_path / "STOP").touch()
    o = await e.submit(buy_eur())
    assert o.state is OrderState.REJECTED and "STOP" in o.reasons[0]


async def test_stop_all_closes_only_app_managed_positions(tmp_path: Path) -> None:
    live = broker()
    e = await engine(tmp_path, AutonomyLevel.AUTO, live=live)
    await e.submit(buy_eur())
    await live.place(
        OrderIntent(symbol="XAUUSD.m", side=Side.BUY, lots=Decimal("0.01"), stop_loss=Decimal("2390"))
    )
    (tmp_path / "STOP_ALL").touch()
    rep = await e.reconcile()
    assert len(rep.stop_all_closed) == 1
    assert [p.symbol for p in await live.positions()] == ["XAUUSD.m"]


# ---------------------------------------------------------------- reconciliation


async def test_reconcile_adopts_a_manual_trade(tmp_path: Path) -> None:
    """Acceptance: a trade opened outside the app is adopted on the next 5-second cycle."""
    live = broker()
    e = await engine(tmp_path, AutonomyLevel.AUTO, live=live)
    await live.place(
        OrderIntent(symbol="XAUUSD.m", side=Side.SELL, lots=Decimal("0.02"), stop_loss=Decimal("2410"))
    )
    rep = await e.reconcile()
    assert len(rep.adopted) == 1 and "position_adopted" in e.audit.names()  # type: ignore[attr-defined]
    assert (await e.reconcile()).adopted == []


async def test_reconcile_sees_stop_outs_and_counts_the_loss(tmp_path: Path) -> None:
    live = broker()
    e = await engine(tmp_path, AutonomyLevel.AUTO, live=live)
    o = await e.submit(buy_eur())
    live.feed_bar("EURUSD", flat_bar(TUE + timedelta(minutes=1), "1.07700"))  # through the stop
    rep = await e.reconcile()
    assert rep.closed == [o.position_id] and o.state is OrderState.CLOSED
    assert e.risk.ledger.state.consecutive_losses == 1


class VanishingBroker(PaperBroker):
    """A platform that loses a position without any closing deal (data problem)."""

    async def history(self, start: datetime, end: datetime) -> list[Any]:
        return []


async def test_unexplained_mismatch_pauses_auto(tmp_path: Path) -> None:
    live = VanishingBroker([eurusd()], PaperConfig(default_spread_points={"EURUSD": 10}))
    live.feed_bar("EURUSD", flat_bar(TUE, "1.08000"))
    e = await engine(tmp_path, AutonomyLevel.AUTO, live=live)
    await e.submit(buy_eur())
    live.state.positions.clear()
    rep = await e.reconcile()
    assert rep.mismatches and e.permissions.state.auto_paused
    assert e.permissions.effective(None) is AutonomyLevel.APPROVE


class DeafBroker(PaperBroker):
    """Shows the open trades, but cannot read the closing deals for a while."""

    deaf = True

    async def history(self, start: datetime, end: datetime) -> list[Any]:
        if self.deaf:
            raise ConnectionLost("no answer")
        return await super().history(start, end)


async def test_unread_deals_are_asked_again_and_do_not_pause_auto(tmp_path: Path) -> None:
    live = DeafBroker([eurusd()], PaperConfig(default_spread_points={"EURUSD": 10}))
    live.feed_bar("EURUSD", flat_bar(TUE, "1.08000"))
    e = await engine(tmp_path, AutonomyLevel.AUTO, live=live)
    o = await e.submit(buy_eur())
    live.feed_bar("EURUSD", flat_bar(TUE + timedelta(minutes=1), "1.07700"))  # through the stop
    rep = await e.reconcile()
    assert not rep.mismatches and not rep.closed and not e.permissions.state.auto_paused
    live.deaf = False
    assert (await e.reconcile()).closed == [o.position_id]


def test_choosing_auto_again_ends_the_pause(tmp_path: Path) -> None:
    p = PermissionStore("a", tmp_path / "p.sqlite")
    p.set_account_mode(AutonomyLevel.AUTO, TUE, typed_phrase=OVERRIDE_PHRASE)
    p.pause_auto("check")
    assert p.effective(None) is AutonomyLevel.APPROVE
    p.set_account_mode(AutonomyLevel.AUTO, TUE, typed_phrase=OVERRIDE_PHRASE)
    assert p.effective(None) is AutonomyLevel.AUTO


# ---------------------------------------------------------------- no naked trades, no doubles


class NoStopsBroker(PaperBroker):
    """Drops attached stops and refuses to modify: the engine must close the position."""

    async def place(self, intent: OrderIntent) -> OrderAck:
        return await super().place(intent.model_copy(update={"stop_loss": None, "take_profit": None}))

    async def modify(
        self, target_id: str, *, stop_loss: Decimal | None = None, take_profit: Decimal | None = None
    ) -> OrderAck:
        return OrderAck(
            client_order_id="m", status=OrderStatus.REJECTED, error=ErrorCode.INVALID_STOPS, message="no"
        )


async def test_position_closed_when_the_stop_cannot_be_set(tmp_path: Path) -> None:
    live = NoStopsBroker([eurusd()], PaperConfig(default_spread_points={"EURUSD": 10}))
    live.feed_bar("EURUSD", flat_bar(TUE, "1.08000"))
    e = await engine(tmp_path, AutonomyLevel.AUTO, live=live)
    await e.submit(buy_eur())
    assert await live.positions() == [] and "naked_position_closed" in e.audit.names()  # type: ignore[attr-defined]


class FlakyBroker(PaperBroker):
    """Randomly loses the connection before the order arrives, or loses the ANSWER after it was executed,
    and sometimes can't be asked about positions either."""

    def __init__(self, *a: Any, rng: random.Random, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.rng = rng
        self.executed: list[tuple[str, bool]] = []  # (client order id, had a stop) for every order executed

    async def place(self, intent: OrderIntent) -> OrderAck:
        r = self.rng.random()
        if r < 0.2:
            raise ConnectionLost("dropped before sending")
        self.state.acks.pop(
            intent.client_order_id, None
        )  # NOT idempotent: a resend would open a 2nd position
        ack = await super().place(intent)
        if ack.ok:
            self.executed.append((intent.client_order_id, intent.stop_loss is not None))
        if r < 0.45:
            raise ConnectionLost("answer lost")  # executed, but we never hear about it
        return ack

    async def positions(self) -> list[Position]:
        if self.rng.random() < 0.1:
            raise ConnectionLost("can't list positions")
        return await super().positions()


async def test_chaos_never_duplicates_or_leaves_naked_positions(tmp_path: Path) -> None:
    """Acceptance: random disconnects and lost answers never create duplicate or unprotected positions."""
    rng = random.Random(17)
    live = FlakyBroker([eurusd()], PaperConfig(default_spread_points={"EURUSD": 10}), rng=rng)
    live.feed_bar("EURUSD", flat_bar(TUE, "1.08000"))
    rm = risk(max_trades_per_day=100, max_open_positions=50, max_portfolio_heat=Decimal("0.10"), max_margin_share=Decimal(1),
              min_margin_level_pct=Decimal(100), max_cluster_heat=Decimal("0.10"))  # fmt: skip
    e = await engine(tmp_path, AutonomyLevel.AUTO, live=live, rm=rm)
    submitted: list[ManagedOrder] = []
    for _ in range(150):
        try:
            submitted.append(await e.submit(buy_eur(lots=Decimal("0.01"))))
        except ConnectionLost:
            continue  # context could not be read: nothing was sent
        for p in list(live.state.positions.values()):
            if rng.random() < 0.3:
                await PaperBroker.close(live, p.id)
    for _ in range(5):
        with contextlib.suppress(ConnectionLost):
            await e.reconcile()
    positions = await PaperBroker.positions(live)
    coids = [p.client_order_id for p in positions]
    assert len(coids) == len(set(coids)), "duplicate position for one order"
    assert all(p.stop_loss is not None for p in positions), "unprotected position"
    counts: dict[str, int] = {}
    for coid, had_stop in live.executed:
        counts[coid] = counts.get(coid, 0) + 1
        assert had_stop, "an order went out without its stop"
    assert counts and max(counts.values()) == 1, "an order was executed twice"
    lost = sum(1 for o in submitted if any("answer lost" in h.note for h in o.history))
    assert lost > 5, "the chaos did not hit the lost-answer case often enough to prove anything"
    states = {o.state for o in submitted}
    assert OrderState.FILLED in states or OrderState.CLOSED in states


# ---------------------------------------------------------------- pre-send audit


def _order(**kw: Any) -> ManagedOrder:
    intent = OrderIntent(
        symbol="EURUSD",
        side=Side.BUY,
        lots=Decimal("0.10"),
        stop_loss=Decimal("1.07800"),
        take_profit=Decimal("1.08400"),
    )
    return ManagedOrder(
        intent=intent, mode=AutonomyLevel.AUTO, created_at=TUE, approved_lots=Decimal("0.10"), **kw
    )


def _audit(
    order: ManagedOrder,
    quote: Quote,
    *,
    positions: Sequence[Position] = (),
    kill: bool = False,
    at_approval: set[str] | None = None,
) -> list[str]:
    acct = AccountState(
        account_id="a", currency="USD", balance=Decimal(10000), equity=Decimal(10000), as_of=TUE
    )
    return pre_send_audit(order, eurusd(), quote, acct, positions, QUOTE_TIME, settings=RiskSettings(),
                          correlations=Correlations(), positions_at_approval=at_approval or set(), kill_switch=kill,
                          connected=True)  # fmt: skip


def test_pre_send_audit() -> None:
    fresh = Quote(symbol="EURUSD", ts=QUOTE_TIME, bid=Decimal("1.08000"), ask=Decimal("1.08010"))
    assert _audit(_order(planned_entry=Decimal("1.08010")), fresh) == []
    stale = fresh.model_copy(update={"ts": QUOTE_TIME - timedelta(seconds=30)})
    assert any("old" in p for p in _audit(_order(), stale))
    ran = _audit(_order(planned_entry=Decimal("1.08150")), fresh)  # 14 pips away; half the stop is ~10
    assert any("moved too far" in p for p in ran)
    assert any("kill switch" in p for p in _audit(_order(), fresh, kill=True))
    big = _order()
    big.approved_lots = Decimal("0.05")
    assert any("larger than" in p for p in _audit(big, fresh))
    gbp = Position(
        id="new",
        symbol="GBPUSD",
        side=Side.BUY,
        lots=Decimal("0.1"),
        open_price=Decimal("1.27"),
        open_time=TUE,
    )
    assert any("related position" in p for p in _audit(_order(), fresh, positions=[gbp]))
    wide = fresh.model_copy(update={"ask": Decimal("1.08050")})
    assert any("Spread widened" in p for p in _audit(_order(), wide))


def test_illegal_state_change() -> None:
    o = _order()
    with pytest.raises(IllegalTransition):
        o.move(OrderState.FILLED, TUE)


# ---------------------------------------------------------------- trade management


def test_trailing_stop_only_tightens_and_partial_take_profit() -> None:
    spec = eurusd()
    p = Position(id="P1", symbol="EURUSD", side=Side.BUY, lots=Decimal("0.10"), open_price=Decimal("1.08000"),
                 open_time=TUE, stop_loss=Decimal("1.07800"))  # fmt: skip
    rules = ManagementRules(trail=Trail.CHANDELIER, trail_atr=Decimal(3), partial_at_r=Decimal(1))
    up = BarState(close=Decimal("1.08250"), highest_since_entry=Decimal("1.08300"), lowest_since_entry=Decimal("1.07950"),
                  atr=Decimal("0.00050"), bars_held=5)  # fmt: skip
    acts = manage(p, spec, up, rules, initial_stop=Decimal("1.07800"))
    assert [a.kind for a in acts] == ["partial_close", "move_stop"]
    assert acts[0].lots == Decimal("0.05") and acts[1].stop == Decimal(
        "1.08150"
    )  # chandelier beats breakeven
    down = BarState(close=Decimal("1.07900"), highest_since_entry=Decimal("1.08000"), lowest_since_entry=Decimal("1.07850"),
                    atr=Decimal("0.00100"), bars_held=5)  # fmt: skip
    assert (
        manage(p, spec, down, ManagementRules(trail=Trail.CHANDELIER), initial_stop=Decimal("1.07800")) == []
    )


def test_time_stop() -> None:
    p = Position(
        id="P1",
        symbol="EURUSD",
        side=Side.SELL,
        lots=Decimal("0.10"),
        open_price=Decimal("1.08000"),
        open_time=TUE,
    )
    b = BarState(close=Decimal("1.08010"), highest_since_entry=Decimal("1.0805"), lowest_since_entry=Decimal("1.0795"),
                 atr=Decimal("0.0005"), bars_held=12)  # fmt: skip
    (a,) = manage(p, eurusd(), b, ManagementRules(time_stop_bars=10), initial_stop=Decimal("1.08200"))
    assert a.kind == "close" and "Time stop" in a.reason


async def test_engine_refuses_to_widen_a_stop(tmp_path: Path) -> None:
    e = await engine(tmp_path)
    o = await e.submit(buy_eur())
    assert o.position_id is not None
    assert not await e.apply(Action("move_stop", o.position_id, stop=Decimal("1.07700")), paper=True)
    assert await e.apply(Action("move_stop", o.position_id, stop=Decimal("1.07900")), paper=True)
    (p,) = await e.paper.positions()
    assert p.stop_loss == Decimal("1.07900")


async def test_trades_held_over_a_week_count_their_entry_costs(tmp_path: Path) -> None:
    """The risk ledger must see the whole trade (entry commission included), not only the last 7 days of deals."""
    from app.domain import SwapMode

    clock = Clock(QUOTE_TIME)
    paper = PaperBroker([eurusd(swap_mode=SwapMode.NONE)], PaperConfig(commission_per_lot_side=Decimal(5)))
    paper.feed_bar("EURUSD", flat_bar(TUE, "1.08000"))
    e = await engine(tmp_path, paper=paper, clock=clock)
    o = await e.submit(buy_eur(lots=Decimal("0.2")))
    assert o.state is OrderState.FILLED
    later = TUE + timedelta(days=10)
    paper.feed_bar("EURUSD", flat_bar(later, "1.08008"))  # +$1.60 on 0.2 lots; commissions $1 + $1
    (p,) = await paper.positions()
    await paper.close(p.id)
    clock.t = later + timedelta(minutes=2)
    rep = await e.reconcile(paper=True)
    assert rep.closed == [p.id] and e.risk.ledger.state.consecutive_losses == 1  # net -0.40: a loss
