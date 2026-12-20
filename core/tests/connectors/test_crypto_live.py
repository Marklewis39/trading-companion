"""Read-only checks against real exchanges' PUBLIC market data (no keys, no orders).

Run:  pytest --run-network -m network
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest

from app.connectors.crypto import CryptoConnector, CryptoSettings
from app.domain import AssetClass, Timeframe

pytestmark = pytest.mark.network


@pytest.mark.parametrize("exchange", ["binance", "bybit"])
@pytest.mark.parametrize(("market_type", "symbol"), [("spot", "BTC/USDT"), ("swap", "BTC/USDT:USDT")])
async def test_public_market_data(exchange: str, market_type: str, symbol: str) -> None:
    c = CryptoConnector(CryptoSettings(exchange=exchange, market_type=market_type, websocket=False))  # type: ignore[arg-type]
    await c.connect()
    try:
        spec = await c.spec(symbol)
        assert spec.asset_class is (
            AssetClass.CRYPTO_SPOT if market_type == "spot" else AssetClass.CRYPTO_PERP
        )
        assert spec.min_notional is not None and spec.lot_step > 0
        q = await c.quote(symbol)
        assert q.ask >= q.bid > 0
        assert datetime.now(UTC) - q.ts < timedelta(minutes=5)
        end = datetime.now(UTC)
        bars = await c.get_bars(symbol, Timeframe.H1, end - timedelta(days=60), end)
        assert len(bars) > 60 * 24 - 10  # more than one page of 1,000
        assert all(b.ts_close <= end for b in bars)
        assert all(b2.ts_open - b1.ts_open == timedelta(hours=1) for b1, b2 in pairwise(bars))
        if market_type == "swap":
            f = await c.funding(symbol)
            assert abs(f.rate) < 0.01
        assert len(await c.list_symbols()) > 100
    finally:
        await c.disconnect()


async def test_usdt_peg_check() -> None:
    c = CryptoConnector(CryptoSettings(exchange="binance", websocket=False))
    await c.connect()
    try:
        peg = await c.stablecoin_peg()
        assert abs(peg.usdt_in_usd - 1) < 0.05
    finally:
        await c.disconnect()
