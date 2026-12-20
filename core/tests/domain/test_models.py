from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.domain import (
    AutonomyLevel,
    Bar,
    OrderIntent,
    OrderType,
    Permissions,
    ProbEstimate,
    Quote,
    RiskSettings,
    Side,
    Signal,
    Timeframe,
    TradePlanRequest,
    canonical_symbol,
    uuid7,
)
from tests.factories import btcusdt, eurusd, usdjpy, xauusd

T0 = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("raw", "canon"),
    [
        ("XAUUSD.m", "XAUUSD"),
        ("XAUUSD#", "XAUUSD"),
        ("XAUUSDm", "XAUUSD"),
        ("GOLD", "XAUUSD"),
        ("eurusd.pro", "EURUSD"),
        ("US30", "US30"),
        ("btc/usdt", "BTC/USDT"),
    ],
)
def test_canonical_symbol(raw: str, canon: str) -> None:
    assert canonical_symbol(raw) == canon


def test_spec_canonical_and_pips() -> None:
    assert xauusd().canonical == "XAUUSD"
    assert eurusd().pip_size == Decimal("0.0001")
    assert usdjpy().pip_size == Decimal("0.01")
    assert not btcusdt().can_short and btcusdt().is_24_7


def test_bar_rejects_naive_time_and_bad_ohlc() -> None:
    with pytest.raises(ValidationError):
        Bar(ts_open=datetime(2026, 1, 1), ts_close=datetime(2026, 1, 1, 0, 1),  # noqa: DTZ001
            open=Decimal(1), high=Decimal(2), low=Decimal(1), close=Decimal(1))  # fmt: skip
    with pytest.raises(ValidationError, match="low <= open"):
        Bar(ts_open=T0, ts_close=T0 + timedelta(minutes=1),
            open=Decimal(3), high=Decimal(2), low=Decimal(1), close=Decimal(1))  # fmt: skip


def test_quote_spread() -> None:
    q = Quote(symbol="EURUSD", ts=T0, bid=Decimal("1.08000"), ask=Decimal("1.08012"))
    assert q.spread == Decimal("0.00012")
    with pytest.raises(ValidationError):
        Quote(symbol="EURUSD", ts=T0, bid=Decimal("1.1"), ask=Decimal("1.0"))


def test_order_intent_rules() -> None:
    i = OrderIntent(symbol="EURUSD", side=Side.BUY, lots=Decimal("0.1"))
    assert len(i.client_order_id) == 36
    with pytest.raises(ValidationError, match="need a price"):
        OrderIntent(symbol="EURUSD", side=Side.BUY, lots=Decimal("0.1"), type=OrderType.LIMIT)


def test_uuid7_is_time_ordered_and_versioned() -> None:
    a, b = uuid7(), uuid7()
    assert a.version == 7
    assert str(a)[:8] <= str(b)[:8]


def test_signal_geometry_checked() -> None:
    with pytest.raises(ValidationError, match="stop < entry < target"):
        Signal(strategy_id="s", symbol="XAUUSD", timeframe=Timeframe.H1, side=Side.BUY,
               entry=Decimal(100), stop=Decimal(101), targets=[Decimal(105)],
               created_at=T0, expires_at=T0 + timedelta(hours=1))  # fmt: skip


def test_prob_band() -> None:
    p = ProbEstimate(point=0.55, low=0.52, high=0.57, n=1340, method="metalabel", breakeven_after_costs=0.36)
    assert p.band() == "50-60%"


def test_risk_settings_hard_cap() -> None:
    with pytest.raises(ValidationError, match="hard cap"):
        RiskSettings(risk_per_trade=Decimal("0.03"))


def test_permissions_ladder() -> None:
    p = Permissions(account_id="hfm-1", read_account=True, autonomy=AutonomyLevel.APPROVE)
    assert p.can_place_live_orders and p.needs_confirmation
    assert not Permissions(account_id="x").can_place_live_orders


def test_trade_plan_time_limit_bounds() -> None:
    TradePlanRequest(symbol="XAUUSD", capital=Decimal(500), target_profit=Decimal(25),
                     time_limit=timedelta(hours=8))  # fmt: skip
    with pytest.raises(ValidationError, match="time limit"):
        TradePlanRequest(symbol="XAUUSD", capital=Decimal(500), target_profit=Decimal(25),
                         time_limit=timedelta(minutes=1))  # fmt: skip


def test_no_float_money_fields() -> None:
    """Guard: money/price fields in domain models must be Decimal, never float."""
    src = (Path(__file__).parents[2] / "app" / "domain").glob("*.py")
    allowed = {
        "point",
        "low",
        "high",
        "breakeven_after_costs",
        "target_return",
        "max_loss",
        "correlation_threshold",
    }  # probabilities and statistics, not money
    for f in src:
        for line in f.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if ": float" in s and not s.startswith(("def ", "#")):
                name = s.split(":")[0].strip()
                assert name in allowed, f"{f.name}: '{name}' is float; use Decimal for money/prices"
