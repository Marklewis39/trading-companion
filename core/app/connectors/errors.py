"""Connector error taxonomy (T02). Every connector maps its native errors to these classes.

Connectivity problems are raised as exceptions. Business rejections (bad volume, bad stops,
no margin) come back as an ``OrderAck`` with ``error`` set, so callers can explain them.
"""

from __future__ import annotations

from typing import ClassVar

from app.domain.trading import ErrorCode


class ConnectorError(Exception):
    code: ClassVar[ErrorCode] = ErrorCode.UNKNOWN
    retryable: ClassVar[bool] = False

    def __init__(self, message: str = "", *, retry_after: float | None = None) -> None:
        super().__init__(message or self.code.value)
        self.retry_after = retry_after


class ConnectionLost(ConnectorError):
    code = ErrorCode.CONNECTION_LOST
    retryable = True


class AuthFailed(ConnectorError):
    code = ErrorCode.AUTH_FAILED


class MarketClosed(ConnectorError):
    code = ErrorCode.MARKET_CLOSED


class InsufficientMargin(ConnectorError):
    code = ErrorCode.INSUFFICIENT_MARGIN


class InvalidVolume(ConnectorError):
    code = ErrorCode.INVALID_VOLUME


class InvalidStops(ConnectorError):
    code = ErrorCode.INVALID_STOPS


class PriceChanged(ConnectorError):
    """Requote/price moved. Not retried automatically: the user must see the new price."""

    code = ErrorCode.PRICE_CHANGED


class RateLimited(ConnectorError):
    code = ErrorCode.RATE_LIMITED
    retryable = True


class PermissionDenied(ConnectorError):
    code = ErrorCode.PERMISSION_DENIED


class NotFound(ConnectorError):
    code = ErrorCode.NOT_FOUND


class UnknownError(ConnectorError):
    code = ErrorCode.UNKNOWN


ERROR_BY_CODE: dict[ErrorCode, type[ConnectorError]] = {
    cls.code: cls
    for cls in (
        ConnectionLost,
        AuthFailed,
        MarketClosed,
        InsufficientMargin,
        InvalidVolume,
        InvalidStops,
        PriceChanged,
        RateLimited,
        PermissionDenied,
        NotFound,
        UnknownError,
    )
}
