"""Pure conversions between ccxt structures and the domain model."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import ccxt.async_support as ccxt

from app.connectors.errors import AuthFailed, ConnectionLost, ConnectorError, RateLimited
from app.domain import AssetClass, ErrorCode, SymbolSpec, TradingHours

PRECISION_DECIMAL_PLACES = 2
PRECISION_SIGNIFICANT_DIGITS = 3
PRECISION_TICK_SIZE = 4
BIG = Decimal("1000000000")


def dec(x: Any) -> Decimal:
    return Decimal(repr(float(x))) if not isinstance(x, Decimal) else x


def step_from_precision(value: Any, mode: int) -> Decimal:
    """ccxt precision → a step size (tick for prices, lot step for amounts)."""
    if value is None:
        raise ValueError("market has no precision")
    if mode == PRECISION_TICK_SIZE:
        return dec(value)
    if mode == PRECISION_DECIMAL_PLACES:
        return Decimal(1).scaleb(-int(value))
    raise ValueError("significant-digit precision is not supported")


def digits_of(step: Decimal) -> int:
    exponent = step.normalize().as_tuple().exponent
    assert isinstance(exponent, int)
    return max(0, -exponent)


def market_spec(market: dict[str, Any], precision_mode: int, *, leverage: int = 1) -> SymbolSpec:
    """Spot or LINEAR perpetual market → SymbolSpec. Lots = base amount (spot) or contracts (perp)."""
    if market.get("inverse"):
        raise ValueError(f"{market['symbol']}: inverse contracts are not supported (P&L in the coin)")
    is_perp = bool(market.get("swap"))
    if not is_perp and not market.get("spot"):
        raise ValueError(f"{market['symbol']}: only spot and perpetual swaps are supported")
    tick = step_from_precision(market["precision"]["price"], precision_mode)
    lot_step = step_from_precision(market["precision"]["amount"], precision_mode)
    contract = dec(market.get("contractSize") or 1)
    limits = market.get("limits") or {}
    amount = limits.get("amount") or {}
    cost = limits.get("cost") or {}
    lev_max = (limits.get("leverage") or {}).get("max")
    lot_min = max(dec(amount["min"]), lot_step) if amount.get("min") else lot_step
    leverage = max(1, leverage)
    return SymbolSpec(
        symbol=str(market["symbol"]),
        asset_class=AssetClass.CRYPTO_PERP if is_perp else AssetClass.CRYPTO_SPOT,
        base=str(market["base"]),
        quote=str(market["quote"]),
        tick_value_ccy=str(market.get("settle") or market["quote"]),
        digits=digits_of(tick),
        tick_size=tick,
        tick_value=tick * contract,
        contract_size=contract,
        lot_min=lot_min,
        lot_max=dec(amount["max"]) if amount.get("max") else BIG,
        lot_step=lot_step,
        margin_rate=Decimal(1) if not is_perp else Decimal(1) / leverage,
        trading_hours=TradingHours.ALWAYS,
        funding_interval_hours=8 if is_perp else None,
        max_leverage=dec(lev_max) if lev_max else None,
        min_notional=dec(cost["min"]) if cost.get("min") else None,
        maker_fee=dec(market["maker"]) if market.get("maker") is not None else None,
        taker_fee=dec(market["taker"]) if market.get("taker") is not None else None,
    )


def order_tag(client_order_id: str) -> str:
    """Exchange-safe clientOrderId ("tc" + 20 hex): Binance/Bybit allow 36 chars of [A-Za-z0-9_-]."""
    return "tc" + hashlib.blake2b(client_order_id.encode(), digest_size=10).hexdigest()


# --- errors ------------------------------------------------------------------------------------

_BUSINESS: list[tuple[type[Exception], ErrorCode, str]] = [
    (ccxt.InsufficientFunds, ErrorCode.INSUFFICIENT_MARGIN, "Not enough funds for this order."),
    (ccxt.OrderNotFound, ErrorCode.NOT_FOUND, "The exchange cannot find that order."),
    (ccxt.BadSymbol, ErrorCode.NOT_FOUND, "The exchange does not list that market."),
    (ccxt.PermissionDenied, ErrorCode.PERMISSION_DENIED, "The API key is not allowed to do this."),
    (ccxt.AccountSuspended, ErrorCode.PERMISSION_DENIED, "The exchange account is suspended."),
    (ccxt.InvalidOrder, ErrorCode.INVALID_ORDER, "The exchange rejected the order."),
    (ccxt.BadRequest, ErrorCode.INVALID_ORDER, "The exchange rejected the request."),
]


def business_error(e: Exception) -> tuple[ErrorCode, str] | None:
    """Rejections that become an OrderAck. Returns None for problems that must be raised instead."""
    for cls, code, message in _BUSINESS:
        if isinstance(e, cls):
            return code, f"{message} ({_short(e)})"
    return None


def raise_connector_error(e: Exception) -> None:
    """Network, rate-limit and auth problems become ConnectorErrors (retryable where it is safe)."""
    if isinstance(e, ccxt.RateLimitExceeded | ccxt.DDoSProtection):
        raise RateLimited(_short(e), retry_after=2.0) from e
    if isinstance(e, ccxt.AuthenticationError):
        raise AuthFailed(f"The exchange refused the API key: {_short(e)}") from e
    if isinstance(e, ccxt.NetworkError):
        raise ConnectionLost(_short(e)) from e
    raise ConnectorError(_short(e)) from e


def _short(e: Exception) -> str:
    text = str(e).strip()
    return text if len(text) <= 240 else text[:237] + "..."


# --- API key permissions ------------------------------------------------------------------------


@dataclass(frozen=True)
class KeyPermissions:
    """What an API key may do. ``None`` = the exchange gives no way to check."""

    withdraw: bool | None
    trade: bool | None
    ip_restricted: bool | None

    @property
    def verified(self) -> bool:
        return self.withdraw is not None


async def check_key_permissions(exchange: Any) -> KeyPermissions:
    """Ask the exchange what the key can do (Binance and Bybit); other exchanges are 'unverified'."""
    name = str(getattr(exchange, "id", ""))
    if name == "binance":
        r = await exchange.sapi_get_account_apirestrictions()
        return KeyPermissions(
            withdraw=bool(r.get("enableWithdrawals")),
            trade=bool(r.get("enableSpotAndMarginTrading") or r.get("enableFutures")),
            ip_restricted=bool(r.get("ipRestrict")),
        )
    if name == "bybit":
        r = (await exchange.private_get_v5_user_query_api()).get("result", {})
        perms = r.get("permissions") or {}
        wallet = [str(p).lower() for p in perms.get("Wallet") or []]
        trade_lists = [perms.get(k) or [] for k in ("Spot", "ContractTrade", "Derivatives")]
        return KeyPermissions(
            withdraw=any("withdraw" in p for p in wallet),
            trade=str(r.get("readOnly", "0")) in ("0", "False", "false") and any(trade_lists),
            ip_restricted=bool(r.get("ips")) and r.get("ips") != ["*"],
        )
    return KeyPermissions(withdraw=None, trade=None, ip_restricted=None)
