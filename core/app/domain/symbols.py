"""Symbols and contract specifications."""

from __future__ import annotations

import re
from decimal import Decimal
from enum import StrEnum

from pydantic import Field, model_validator

from .base import DomainModel
from .money import ZERO


class AssetClass(StrEnum):
    FX = "fx"
    METAL = "metal"
    INDEX = "index"
    ENERGY = "energy"
    CRYPTO_SPOT = "crypto_spot"
    CRYPTO_PERP = "crypto_perp"
    CRYPTO_CFD = "crypto_cfd"  # broker CFD on a coin (MT5): can be shorted, no funding
    STOCK = "stock"


class SwapMode(StrEnum):
    NONE = "none"
    MONEY = "money"  # swap_long/short = money (swap_ccy) per lot per night
    POINTS = "points"  # swap_long/short = points per lot per night


class TradingHours(StrEnum):
    ALWAYS = "always"  # crypto: 24/7
    FX_WEEK = "fx_week"  # Sun 17:00 → Fri 17:00 New York time (FX, metals, most CFDs)


# Currency and metal codes used to recognise six-letter FX/metal symbols behind broker suffixes.
_CODES = {
    "USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD", "SEK", "NOK", "DKK", "SGD", "HKD", "CNH",
    "MXN", "ZAR", "TRY", "PLN", "HUF", "CZK", "KES", "NGN", "INR", "THB",
    "XAU", "XAG", "XPT", "XPD",
}  # fmt: skip
_ALIASES = {
    "GOLD": "XAUUSD", "SILVER": "XAGUSD",
    "DJ30": "US30", "WS30": "US30", "DOW30": "US30", "US30CASH": "US30", "USA30": "US30",
    "USTEC": "NAS100", "NAS100": "NAS100", "NDX100": "NAS100", "US100": "NAS100", "USTECH": "NAS100",
    "USA100": "NAS100",
    "SPX500": "US500", "US500": "US500", "SP500": "US500", "USA500": "US500",
    "JP225": "JP225", "JPN225": "JP225",
    "GER40": "GER40", "DE40": "GER40", "GER30": "GER40", "DE30": "GER40", "DAX40": "GER40",
    "UK100": "UK100", "FTSE100": "UK100",
    "USOIL": "USOIL", "WTI": "USOIL", "XTIUSD": "USOIL", "CRUDEOIL": "USOIL",
    "UKOIL": "UKOIL", "BRENT": "UKOIL", "XBRUSD": "UKOIL",
}  # fmt: skip


def canonical_symbol(raw: str) -> str:
    """Map a broker/exchange symbol to the app's canonical name.

    ``XAUUSD.m`` / ``XAUUSD#`` / ``XAUUSDm`` / ``GOLD`` → ``XAUUSD``; ``btc/usdt`` → ``BTC/USDT``.
    Crypto symbols keep ccxt's ``BASE/QUOTE[:SETTLE]`` form.
    """
    s = raw.strip().upper()
    if "/" in s:
        return s
    raw_base = re.split(r"[.#+_\-]", raw.strip(), maxsplit=1)[0]
    stripped = re.sub(r"[a-z]+$", "", raw_base)  # Exness/HFM style lower-case suffix: XAUUSDm, US30c
    base = (stripped or raw_base).upper()
    if base in _ALIASES:
        return _ALIASES[base]
    if len(base) >= 6 and base[:3] in _CODES and base[3:6] in _CODES:
        return base[:6]
    return base


class SymbolSpec(DomainModel):
    """Contract specification, read from the broker/exchange, never hard-coded.

    ``tick_value`` is the money value of one ``tick_size`` move for 1 lot, expressed in
    ``tick_value_ccy`` (MT5 reports it in the account currency; crypto exchanges in the quote currency).
    """

    symbol: str = Field(description="Broker's own name, e.g. 'XAUUSD.m'")
    canonical: str = ""
    asset_class: AssetClass
    base: str
    quote: str
    tick_value_ccy: str
    digits: int = Field(ge=0, le=18)
    tick_size: Decimal = Field(gt=0)
    tick_value: Decimal = Field(gt=0)
    contract_size: Decimal = Field(gt=0, description="Units of base per 1 lot")
    lot_min: Decimal = Field(gt=0)
    lot_max: Decimal = Field(gt=0)
    lot_step: Decimal = Field(gt=0)
    margin_rate: Decimal = Field(gt=0, le=1, description="Fraction of notional required as margin")
    stops_level_points: int = Field(default=0, ge=0, description="Min SL/TP distance from price, points")
    freeze_level_points: int = Field(
        default=0,
        ge=0,
        description="Closer than this to its stop or target, a trade cannot be changed, points",
    )
    swap_mode: SwapMode = SwapMode.NONE
    swap_long: Decimal = ZERO
    swap_short: Decimal = ZERO
    swap_ccy: str | None = Field(default=None, description="Currency of money swaps; None = tick_value_ccy")
    swap_triple_weekday: int = Field(default=2, ge=0, le=6, description="0=Mon … 2=Wed")
    trading_hours: TradingHours = TradingHours.FX_WEEK
    funding_interval_hours: int | None = Field(default=None, description="Perpetuals only")
    max_leverage: Decimal | None = None
    tradable: bool = Field(default=True, description="False when the broker takes no new trades on it")
    pip_size_override: Decimal | None = None
    min_notional: Decimal | None = Field(default=None, ge=0, description="Smallest order value (quote ccy)")
    maker_fee: Decimal | None = Field(default=None, description="Fraction of notional, e.g. 0.001")
    taker_fee: Decimal | None = Field(default=None, description="Fraction of notional, e.g. 0.001")

    @model_validator(mode="after")
    def _check(self) -> SymbolSpec:
        if not self.canonical:
            object.__setattr__(self, "canonical", canonical_symbol(self.symbol))
        if self.lot_min > self.lot_max:
            raise ValueError("lot_min must be <= lot_max")
        if self.asset_class is AssetClass.CRYPTO_PERP and not self.funding_interval_hours:
            raise ValueError("perpetual contracts need funding_interval_hours")
        return self

    @property
    def point(self) -> Decimal:
        """Smallest price increment by digits (MT5 'point')."""
        return Decimal(1).scaleb(-self.digits)

    @property
    def pip_size(self) -> Decimal:
        """Conventional pip. FX: 0.0001 (0.01 for JPY quotes); other assets: override or one point x10."""
        if self.pip_size_override is not None:
            return self.pip_size_override
        if self.asset_class is AssetClass.FX:
            return Decimal("0.01") if self.quote == "JPY" else Decimal("0.0001")
        return self.point * 10

    @property
    def is_24_7(self) -> bool:
        return self.trading_hours is TradingHours.ALWAYS

    @property
    def can_short(self) -> bool:
        return self.asset_class is not AssetClass.CRYPTO_SPOT
