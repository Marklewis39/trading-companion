"""Realistic contract specs used across tests (typical MT5 retail values)."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from app.domain import AssetClass, Bar, SwapMode, SymbolSpec, TradingHours


def eurusd(**kw: object) -> SymbolSpec:
    base: dict[str, object] = dict(
        symbol="EURUSD", asset_class=AssetClass.FX, base="EUR", quote="USD", tick_value_ccy="USD",
        digits=5, tick_size=Decimal("0.00001"), tick_value=Decimal("1"), contract_size=Decimal("100000"),
        lot_min=Decimal("0.01"), lot_max=Decimal("100"), lot_step=Decimal("0.01"),
        margin_rate=Decimal("0.0333333"), stops_level_points=0,
        swap_mode=SwapMode.MONEY, swap_long=Decimal("-7.5"), swap_short=Decimal("2.1"),
    )  # fmt: skip
    base.update(kw)
    return SymbolSpec.model_validate(base)


def xauusd(**kw: object) -> SymbolSpec:
    base: dict[str, object] = dict(
        symbol="XAUUSD.m", asset_class=AssetClass.METAL, base="XAU", quote="USD", tick_value_ccy="USD",
        digits=2, tick_size=Decimal("0.01"), tick_value=Decimal("1"), contract_size=Decimal("100"),
        lot_min=Decimal("0.01"), lot_max=Decimal("50"), lot_step=Decimal("0.01"),
        margin_rate=Decimal("0.05"), swap_mode=SwapMode.MONEY,
        swap_long=Decimal("-45"), swap_short=Decimal("20"),
    )  # fmt: skip
    base.update(kw)
    return SymbolSpec.model_validate(base)


def usdjpy(**kw: object) -> SymbolSpec:
    base: dict[str, object] = dict(
        symbol="USDJPY", asset_class=AssetClass.FX, base="USD", quote="JPY", tick_value_ccy="JPY",
        digits=3, tick_size=Decimal("0.001"), tick_value=Decimal("100"), contract_size=Decimal("100000"),
        lot_min=Decimal("0.01"), lot_max=Decimal("100"), lot_step=Decimal("0.01"),
        margin_rate=Decimal("0.0333333"),
    )  # fmt: skip
    base.update(kw)
    return SymbolSpec.model_validate(base)


def btcusdt(**kw: object) -> SymbolSpec:
    base: dict[str, object] = dict(
        symbol="BTC/USDT", asset_class=AssetClass.CRYPTO_SPOT, base="BTC", quote="USDT",
        tick_value_ccy="USDT", digits=2, tick_size=Decimal("0.01"), tick_value=Decimal("0.01"),
        contract_size=Decimal("1"), lot_min=Decimal("0.00001"), lot_max=Decimal("9000"),
        lot_step=Decimal("0.00001"), margin_rate=Decimal("1"), trading_hours=TradingHours.ALWAYS,
    )  # fmt: skip
    base.update(kw)
    return SymbolSpec.model_validate(base)


def bar(ts: datetime, o: str, h: str, lo: str, c: str, *, minutes: int = 1, spread: str | None = None) -> Bar:
    """Bid bar from string prices (keeps tests free of float)."""
    return Bar(
        ts_open=ts,
        ts_close=ts + timedelta(minutes=minutes),
        open=Decimal(o),
        high=Decimal(h),
        low=Decimal(lo),
        close=Decimal(c),
        spread=None if spread is None else Decimal(spread),
    )


def flat_bar(ts: datetime, price: str, *, minutes: int = 1) -> Bar:
    return bar(ts, price, price, price, price, minutes=minutes)


def btc_perp(**kw: object) -> SymbolSpec:
    base: dict[str, object] = dict(
        symbol="BTC/USDT:USDT", asset_class=AssetClass.CRYPTO_PERP, base="BTC", quote="USDT",
        tick_value_ccy="USDT", digits=1, tick_size=Decimal("0.1"), tick_value=Decimal("0.1"),
        contract_size=Decimal("1"), lot_min=Decimal("0.001"), lot_max=Decimal("100"),
        lot_step=Decimal("0.001"), margin_rate=Decimal("0.1"), trading_hours=TradingHours.ALWAYS,
        funding_interval_hours=8,
    )  # fmt: skip
    base.update(kw)
    return SymbolSpec.model_validate(base)
