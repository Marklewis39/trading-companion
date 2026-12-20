"""T01 worked examples and property tests for lot/money arithmetic."""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain import (
    Side,
    StaticFxConverter,
    floor_to_step,
    lots_for_risk,
    lots_valid,
    margin_required,
    money_at_risk,
    price_pnl,
    price_round,
)
from tests.factories import btcusdt, eurusd, usdjpy, xauusd

# ---------------- worked examples from docs/tasks/T01 ----------------


def test_eurusd_50_pips_on_020_lots_is_100_usd() -> None:
    risk = money_at_risk(eurusd(), Decimal("0.20"), Decimal("1.08500"), Decimal("1.08000"), "USD")
    assert risk == Decimal("100")


def test_xauusd_5_dollar_stop_on_010_lots_is_50_usd() -> None:
    risk = money_at_risk(xauusd(), Decimal("0.10"), Decimal("2412.30"), Decimal("2407.30"), "USD")
    assert risk == Decimal("50")


def test_usdjpy_converts_jpy_tick_value_to_usd() -> None:
    fx = StaticFxConverter({("USD", "JPY"): Decimal("150")})
    # 1 lot, 50 pips (0.50 JPY) -> 50,000 JPY -> 333.33 USD at 150
    risk = money_at_risk(usdjpy(), Decimal("1"), Decimal("150.000"), Decimal("149.500"), "USD", fx)
    assert risk.quantize(Decimal("0.01")) == Decimal("333.33")


def test_btcusdt_001_btc_with_800_stop_is_8_usdt() -> None:
    risk = money_at_risk(btcusdt(), Decimal("0.01"), Decimal("60000"), Decimal("59200"), "USDT")
    assert risk == Decimal("8")


def test_missing_fx_rate_is_an_error() -> None:
    with pytest.raises(ValueError, match="FX converter"):
        money_at_risk(usdjpy(), Decimal("1"), Decimal("150"), Decimal("149"), "USD")


# ---------------- sizing ----------------


def test_lots_for_risk_rounds_down() -> None:
    # $100 risk, 58-pip EURUSD stop -> 0.1724 lots -> 0.17 (video 6 example)
    r = lots_for_risk(eurusd(), Decimal("100"), Decimal("1.08580"), Decimal("1.08000"), "USD")
    assert r.ok and r.lots == Decimal("0.17")
    assert r.risk <= Decimal("100")


def test_min_lot_too_risky_is_rejected_not_rounded_up() -> None:
    # $4 account at 0.5% = $0.02 risk; min lot on a $5 gold stop risks $5
    r = lots_for_risk(xauusd(), Decimal("0.02"), Decimal("2412.30"), Decimal("2407.30"), "USD")
    assert not r.ok
    assert r.reason == "below_min_lot"
    assert r.lots == 0
    assert r.min_lot_risk == Decimal("5")


def test_zero_stop_distance_rejected() -> None:
    r = lots_for_risk(eurusd(), Decimal("100"), Decimal("1.1"), Decimal("1.1"), "USD")
    assert not r.ok and r.reason == "zero_stop_distance"


def test_lot_max_caps_size() -> None:
    r = lots_for_risk(eurusd(), Decimal("10000000"), Decimal("1.1"), Decimal("1.0999"), "USD")
    assert r.lots == Decimal("100")


def test_margin_eurusd_one_lot_at_30x() -> None:
    m = margin_required(eurusd(margin_rate=Decimal(1) / 30), Decimal("1"), Decimal("1.08"), "USD")
    assert m.quantize(Decimal("0.01")) == Decimal("3600.00")


def test_pnl_sign_for_sell() -> None:
    p = price_pnl(xauusd(), Side.SELL, Decimal("0.10"), Decimal("2400"), Decimal("2390"), "USD")
    assert p == Decimal("100")


# ---------------- property tests ----------------

_prices = st.decimals(min_value="0.5", max_value="5000", places=2, allow_nan=False, allow_infinity=False)
_risk = st.decimals(min_value="0.01", max_value="100000", places=2, allow_nan=False, allow_infinity=False)


@given(entry=_prices, stop=_prices, risk=_risk)
def test_sizing_never_exceeds_risk_and_is_valid(entry: Decimal, stop: Decimal, risk: Decimal) -> None:
    spec = xauusd()
    r = lots_for_risk(spec, risk, entry, stop, "USD")
    if r.ok:
        assert r.risk <= risk
        assert lots_valid(spec, r.lots)
    else:
        assert r.lots == 0


@given(
    value=st.decimals(min_value="0", max_value="1000", places=6, allow_nan=False, allow_infinity=False),
    step=st.sampled_from([Decimal("0.01"), Decimal("0.1"), Decimal("1"), Decimal("0.00001")]),
)
def test_floor_to_step_never_increases(value: Decimal, step: Decimal) -> None:
    out = floor_to_step(value, step)
    assert out <= value
    assert value - out < step


@given(price=_prices, tick=st.sampled_from([Decimal("0.01"), Decimal("0.25"), Decimal("0.00001")]))
def test_price_round_is_on_grid_and_close(price: Decimal, tick: Decimal) -> None:
    out = price_round(price, tick)
    assert (out / tick) == (out / tick).to_integral_value()
    assert abs(out - price) <= tick / 2
