from __future__ import annotations

from decimal import Decimal
from typing import Any

import ccxt.async_support as ccxt
import pytest

from app.connectors.crypto import check_key_permissions, market_spec
from app.connectors.crypto import mapping as mp
from app.connectors.errors import AuthFailed, ConnectionLost, RateLimited
from app.domain import AssetClass, ErrorCode, Side, money_at_risk
from app.domain.derivatives import liquidation_buffer_error, liquidation_price
from tests.connectors.fake_exchange import _perp, _spot


def test_spot_market_to_spec() -> None:
    spec = market_spec(_spot("BTC", 0.01, 0.00001, 0.00001), 4)
    assert spec.asset_class is AssetClass.CRYPTO_SPOT and not spec.can_short
    assert spec.tick_size == Decimal("0.01") and spec.digits == 2
    assert spec.lot_step == Decimal("0.00001") and spec.min_notional == Decimal("5.0")
    assert spec.taker_fee == Decimal("0.001") and spec.margin_rate == 1
    # risk maths works unchanged: 0.01 BTC with an $800 stop risks $8
    assert money_at_risk(spec, Decimal("0.01"), Decimal("60000"), Decimal("59200"), "USDT") == Decimal("8")


def test_perp_market_to_spec() -> None:
    spec = market_spec(_perp("BTC", 0.1, 0.001), 4, leverage=4)
    assert spec.asset_class is AssetClass.CRYPTO_PERP and spec.can_short
    assert spec.tick_value_ccy == "USDT" and spec.funding_interval_hours == 8
    assert spec.margin_rate == Decimal("0.25") and spec.max_leverage == Decimal("125")


def test_decimal_places_precision_mode() -> None:
    market = _spot("ETH", 2, 4, 0.0001)  # precision given as decimal places
    spec = market_spec(market, mp.PRECISION_DECIMAL_PLACES)
    assert spec.tick_size == Decimal("0.01") and spec.lot_step == Decimal("0.0001")


def test_inverse_contracts_are_refused() -> None:
    market: dict[str, Any] = {**_perp("BTC", 0.5, 1), "inverse": True, "linear": False}
    with pytest.raises(ValueError, match="inverse"):
        market_spec(market, 4)


@pytest.mark.parametrize(("step", "digits"), [("0.01", 2), ("0.5", 1), ("1", 0), ("10", 0), ("1E-8", 8)])
def test_digits_from_step(step: str, digits: int) -> None:
    assert mp.digits_of(Decimal(step)) == digits


def test_client_order_id_is_exchange_safe() -> None:
    tag = mp.order_tag("0192f1d2-aaaa-7bbb-8ccc-1234567890ab")
    assert len(tag) <= 36 and tag.isalnum()


def test_errors_are_split_into_rejections_and_raised_problems() -> None:
    assert mp.business_error(ccxt.InsufficientFunds("x")) == (
        ErrorCode.INSUFFICIENT_MARGIN,
        "Not enough funds for this order. (x)",
    )
    assert mp.business_error(ccxt.OrderNotFound("x"))[0] is ErrorCode.NOT_FOUND  # type: ignore[index]
    assert mp.business_error(ccxt.RequestTimeout("x")) is None
    with pytest.raises(RateLimited):
        mp.raise_connector_error(ccxt.RateLimitExceeded("429"))
    with pytest.raises(ConnectionLost):
        mp.raise_connector_error(ccxt.RequestTimeout("timeout"))
    with pytest.raises(AuthFailed):
        mp.raise_connector_error(ccxt.AuthenticationError("bad key"))


class _Bybit:
    id = "bybit"

    def __init__(self, wallet: list[str], read_only: int = 0, ips: list[str] | None = None) -> None:
        self.result = {
            "readOnly": read_only,
            "ips": ips or ["*"],
            "permissions": {"Wallet": wallet, "Spot": ["SpotTrade"], "ContractTrade": ["Order", "Position"]},
        }

    async def private_get_v5_user_query_api(self) -> dict[str, Any]:
        return {"result": self.result}


async def test_bybit_key_permissions() -> None:
    safe = await check_key_permissions(_Bybit(["AccountTransfer"], ips=["102.0.0.1"]))
    assert safe.withdraw is False and safe.trade and safe.ip_restricted
    risky = await check_key_permissions(_Bybit(["AccountTransfer", "Withdraw"]))
    assert risky.withdraw is True and not risky.ip_restricted


async def test_unknown_exchange_is_unverified() -> None:
    class Other:
        id = "kraken"

    perms = await check_key_permissions(Other())
    assert not perms.verified


def test_liquidation_maths() -> None:
    assert liquidation_price(Side.BUY, Decimal(100), Decimal(10)) == Decimal("90.500")
    assert liquidation_price(Side.SELL, Decimal(100), Decimal(10)) == Decimal("109.500")
    assert liquidation_buffer_error(Side.BUY, Decimal(100), Decimal(97), Decimal(10)) is None
    assert liquidation_buffer_error(Side.BUY, Decimal(100), Decimal(94), Decimal(10)) is not None
