"""No approved order may ever break a limit, whatever the account state or trade idea.

Runs 3,000 random scenarios by default; set TC_RISK_SCENARIOS=100000 for the full acceptance run."""

from __future__ import annotations

import os
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.domain import (
    HARD_MAX_RISK_PER_TRADE,
    AccountState,
    AssetClass,
    Position,
    Quote,
    RiskSettings,
    Side,
    StaticFxConverter,
    SymbolSpec,
)
from app.domain.sizing import lots_valid, margin_required, money_at_risk
from app.risk import MarketContext, RiskLedger, RiskManager, TradeRequest
from tests.factories import btc_perp, btcusdt, eurusd, usdjpy, xauusd

FX = StaticFxConverter({("USD", "JPY"): Decimal("150"), ("USDT", "USD"): Decimal("1")})
SPECS: list[tuple[SymbolSpec, Decimal]] = [
    (eurusd(), Decimal("1.08000")),
    (eurusd(symbol="GBPUSD", base="GBP"), Decimal("1.27000")),
    (xauusd(), Decimal("2400.00")),
    (usdjpy(), Decimal("150.000")),
    (btcusdt(tick_value_ccy="USD", quote="USD"), Decimal("60000.00")),
    (btc_perp(tick_value_ccy="USD", quote="USD"), Decimal("60000.0")),
]
T0 = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


def rnd_price(
    spec: SymbolSpec, base: Decimal, rng: random.Random, spread_ticks: int
) -> tuple[Decimal, Decimal]:
    bid = (base * Decimal(str(rng.uniform(0.95, 1.05)))).quantize(spec.tick_size)
    return bid, bid + spec.tick_size * spread_ticks


def scenario(rng: random.Random) -> tuple[RiskManager, TradeRequest, MarketContext]:
    settings = RiskSettings(
        risk_per_trade=Decimal(str(rng.choice([0.001, 0.0025, 0.005, 0.01, 0.02]))),
        max_open_positions=rng.randint(1, 8),
        max_trades_per_day=rng.randint(1, 8),
    )
    ledger = RiskLedger()
    ledger.state.settings = settings
    equity = Decimal(rng.choice([150, 500, 2_000, 10_000, 100_000]))
    ledger.roll(T0 - timedelta(hours=1), equity * Decimal(str(rng.uniform(0.97, 1.05))))
    ledger.state.peak_equity = max(
        ledger.state.peak_equity, equity * Decimal(str(rng.uniform(1.0, 1.2 if rng.random() < 0.1 else 1.05)))
    )
    ledger.state.trades_today = rng.choice([0, 0, 1, 2, 3, 8])
    ledger.state.losses_today = rng.choice([0, 0, 1, 3])
    ledger.state.consecutive_losses = rng.choice([0, 0, 1, 2])
    ledger.state.last_loss_at = T0 - timedelta(minutes=rng.randint(0, 200))

    spec, base = rng.choice(SPECS)
    bid, ask = rnd_price(spec, base, rng, rng.choice([1, 2, 5, 20, 200] if rng.random() < 0.3 else [1, 2, 5]))
    side = rng.choice([Side.BUY, Side.SELL])
    entry = ask if side is Side.BUY else bid
    dist = (entry * Decimal(str(rng.choice([0.0002, 0.001, 0.003, 0.01, 0.03, 0.08])))).quantize(
        spec.tick_size
    )
    stop = entry - dist * side.sign if rng.random() > 0.05 else None
    target = (
        entry + dist * side.sign * Decimal(str(rng.choice([0.5, 1, 1.5, 2, 3])))
        if rng.random() > 0.1
        else None
    )
    if stop is not None and stop <= 0:
        stop = None
    req = TradeRequest(
        symbol=spec.symbol,
        side=side,
        stop=stop,
        target=target,
        lots=Decimal(rng.choice(["0.01", "0.1", "1", "0.05"])) if rng.random() < 0.2 else None,
        leverage=Decimal(rng.choice([1, 3, 10, 50])) if spec.asset_class is AssetClass.CRYPTO_PERP else None,
        stage_b=rng.random() < 0.3,
        quality=Decimal(str(rng.uniform(0.3, 3))),
    )
    positions = []
    specs = {}
    for i in range(rng.choice([0, 0, 1, 2, 3, 6])):
        ps, pb = rng.choice(SPECS)
        pbid, _ = rnd_price(ps, pb, rng, 2)
        pside = rng.choice([Side.BUY, Side.SELL])
        pstop = pbid - pbid * Decimal("0.005") * pside.sign if rng.random() > 0.2 else None
        positions.append(Position(id=f"p{i}", symbol=ps.symbol, side=pside, lots=ps.lot_min * rng.randint(1, 20),
                                  open_price=pbid, open_time=T0, stop_loss=pstop))  # fmt: skip
        specs[ps.symbol] = ps
    used = equity * Decimal(str(rng.uniform(0, 0.5) if rng.random() < 0.3 else 0))
    account = AccountState(
        account_id="r", currency="USD", balance=equity, equity=equity, margin_used=used, as_of=T0
    )
    c = MarketContext(account=account, spec=spec, quote=Quote(symbol=spec.symbol, ts=T0, bid=bid, ask=ask), now=T0,
                      positions=positions, specs=specs)  # fmt: skip
    return RiskManager(ledger, fx=FX), req, c


def check(m: RiskManager, req: TradeRequest, c: MarketContext) -> bool:
    d = m.evaluate(req, c)
    if not d.approved:
        assert d.reasons or d.lots == 0
        return False
    s, st, a, spec = m.settings, m.ledger.state, c.account, c.spec
    intent = d.intent
    assert intent is not None and intent.stop_loss is not None
    entry = c.quote.ask if req.side is Side.BUY else c.quote.bid
    assert lots_valid(spec, intent.lots)
    risk = money_at_risk(spec, intent.lots, entry, intent.stop_loss, "USD", FX)
    assert risk <= a.equity * HARD_MAX_RISK_PER_TRADE
    assert risk <= a.equity * s.risk_per_trade * s.max_quality_multiplier
    assert (entry - intent.stop_loss) * req.side.sign > 0
    assert len(c.positions) < s.max_open_positions and st.trades_today < s.max_trades_per_day
    assert st.losses_today < s.max_losses_per_day and not st.halted and not st.kill_switch
    assert m.ledger.day_pnl_pct(a.equity) > -s.daily_loss_lock
    heat = sum((m.position_risk(p, c) for p in c.positions), Decimal(0)) + risk
    assert heat <= a.equity * s.max_portfolio_heat
    assert c.quote.spread <= s.max_spread_to_stop * abs(entry - intent.stop_loss)
    if spec.asset_class is AssetClass.FX or spec.asset_class is AssetClass.METAL:
        assert margin_required(spec, intent.lots, entry, "USD", FX) <= s.max_margin_share * a.free_margin
    if req.target is not None:
        assert abs(req.target - entry) >= s.min_reward_risk * abs(entry - intent.stop_loss)
    return True


def test_no_approved_order_breaks_a_limit() -> None:
    n = int(os.environ.get("TC_RISK_SCENARIOS", "3000"))
    rng = random.Random(16)
    approved = 0
    for _ in range(n):
        m, req, c = scenario(rng)
        approved += check(m, req, c)
    assert approved > n * 0.02, f"only {approved} approvals: scenarios too harsh to test anything"
