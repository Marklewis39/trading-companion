"""Crypto connector against the fake exchange: conformance (spot + perp) and the T05 safety rules."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal

import ccxt.async_support as ccxt
import pytest

from app.connectors import Capability, Connector, create
from app.connectors.crypto import CryptoConnector, CryptoSettings
from app.connectors.errors import ConnectionLost, PermissionDenied
from app.domain import ErrorCode, OrderIntent, OrderStatus, OrderType, Side, Timeframe
from tests.connectors.conformance import ConnectorConformance
from tests.connectors.fake_exchange import NOW, NOW_MS, FakeExchange


async def _nosleep(_: float) -> None:
    return None


def make(fake: FakeExchange, keys: bool = True, **settings: object) -> CryptoConnector:
    settings.setdefault("testnet", True)
    return CryptoConnector(
        CryptoSettings.model_validate(settings),
        api_key="k" if keys else None,
        secret="s" if keys else None,
        exchange=fake,
        now=lambda: NOW,
        sleep=_nosleep,
    )


async def connected(fake: FakeExchange, **kw: object) -> CryptoConnector:
    c = make(fake, **kw)
    await c.connect()
    return c


def buy(symbol: str = "BTC/USDT", lots: str = "0.001", **kw: object) -> OrderIntent:
    base: dict[str, object] = {
        "symbol": symbol,
        "side": Side.BUY,
        "lots": Decimal(lots),
        "stop_loss": Decimal("59000"),
    }
    base.update(kw)
    return OrderIntent.model_validate(base)


class TestSpotConformance(ConnectorConformance):
    symbol = "BTC/USDT"

    @pytest.fixture
    async def connector(self) -> AsyncIterator[Connector]:
        c = await connected(FakeExchange())
        yield c
        await c.disconnect()


class TestPerpConformance(ConnectorConformance):
    symbol = "BTC/USDT:USDT"

    @pytest.fixture
    async def connector(self) -> AsyncIterator[Connector]:
        c = await connected(FakeExchange(), market_type="swap")
        yield c
        await c.disconnect()


# ---------------------------------------------------------------- key and account safety


async def test_key_that_can_withdraw_is_refused() -> None:
    fake = FakeExchange(permissions={"enableWithdrawals": True, "enableSpotAndMarginTrading": True})
    c = make(fake, testnet=False)
    with pytest.raises(PermissionDenied, match="WITHDRAW"):
        await c.connect()
    assert fake.closed


async def test_real_account_needs_live_permission() -> None:
    fake = FakeExchange()
    c = await connected(fake, testnet=False)
    assert c.key_permissions is not None and c.key_permissions.ip_restricted
    ack = await c.place(buy())
    assert ack.error is ErrorCode.PERMISSION_DENIED and "REAL-money" in ack.message
    assert fake.created == []
    live = await connected(FakeExchange(), testnet=False, allow_live=True)
    assert (await live.place(buy())).ok


async def test_unverifiable_key_needs_explicit_confirmation() -> None:
    c = await connected(FakeExchange(exchange_id="kraken"), testnet=False, allow_live=True)
    ack = await c.place(buy())
    assert ack.error is ErrorCode.PERMISSION_DENIED and "withdraw" in ack.message
    ok = await connected(
        FakeExchange(exchange_id="kraken"), testnet=False, allow_live=True, allow_unverified_keys=True
    )
    assert (await ok.place(buy())).ok


async def test_without_keys_market_data_works_but_trading_does_not() -> None:
    c = await connected(FakeExchange(), keys=False)
    assert Capability.TRADING not in c.capabilities
    assert (await c.quote("BTC/USDT")).bid == Decimal("60000.00")
    assert (await c.place(buy())).error is ErrorCode.PERMISSION_DENIED


async def test_registry_creates_crypto_connector() -> None:
    assert isinstance(create("ccxt", exchange=FakeExchange()), CryptoConnector)


# ---------------------------------------------------------------- order rules


async def test_orders_below_minimum_value_are_refused_plainly() -> None:
    fake = FakeExchange()
    c = await connected(fake)
    ack = await c.place(buy(lots="0.00005"))  # about $3, minimum is $5
    assert ack.error is ErrorCode.INVALID_VOLUME and "smallest order" in ack.message
    assert fake.created == []


async def test_spot_cannot_be_sold_short() -> None:
    c = await connected(FakeExchange())
    ack = await c.place(
        OrderIntent(symbol="BTC/USDT", side=Side.SELL, lots=Decimal("0.001"), stop_loss=Decimal("61000"))
    )
    assert ack.error is ErrorCode.INVALID_ORDER and "short" in ack.message


async def test_spot_buy_places_a_server_side_stop() -> None:
    fake = FakeExchange()
    c = await connected(fake)
    ack = await c.place(buy(take_profit=Decimal("62000")))
    assert ack.ok and ack.fill_price == Decimal("60000.01")
    stops = [o for o in fake.orders.values() if o["status"] == "open"]
    assert len(stops) == 1 and stops[0]["triggerPrice"] == 59000.0 and stops[0]["side"] == "sell"
    (pos,) = await c.positions()
    assert pos.stop_loss == Decimal("59000") and pos.take_profit == Decimal("62000") and pos.origin == "app"


async def test_perp_uses_isolated_margin_and_reduce_only_protection() -> None:
    fake = FakeExchange()
    c = await connected(fake, market_type="swap", leverage=3)
    ack = await c.place(buy("BTC/USDT:USDT", stop_loss=Decimal("59000"), take_profit=Decimal("62000")))
    assert ack.ok
    assert ("margin", "isolated", "BTC/USDT:USDT") in fake.margin_calls
    assert ("leverage", 3, "BTC/USDT:USDT") in fake.margin_calls
    protective = [o for o in fake.orders.values() if o["status"] == "open"]
    assert len(protective) == 2 and all(o["reduceOnly"] for o in protective)
    await c.place(buy("BTC/USDT:USDT", stop_loss=Decimal("59000")))
    assert sum(1 for call in fake.margin_calls if call[0] == "margin") == 1  # set once per symbol


async def test_stop_beyond_liquidation_buffer_is_refused() -> None:
    c = await connected(FakeExchange(), market_type="swap", leverage=20)
    ack = await c.place(buy("BTC/USDT:USDT", stop_loss=Decimal("57000")))  # 5% away; liquidation ~4.5% away
    assert ack.error is ErrorCode.INVALID_STOPS and "liquidate" in ack.message


async def test_refused_stop_closes_the_new_position_immediately() -> None:
    fake = FakeExchange()
    c = await connected(fake, market_type="swap")
    fake.fail["create_order"] = []

    original = fake.create_order

    async def refuse_stops(*args: object, **kwargs: object) -> dict[str, object]:
        params = args[5] if len(args) > 5 else kwargs.get("params")
        if isinstance(params, dict) and params.get("stopLossPrice"):
            raise ccxt.InvalidOrder("binance Order would immediately trigger.")
        return await original(*args, **kwargs)  # type: ignore[arg-type]

    fake.create_order = refuse_stops  # type: ignore[method-assign]
    ack = await c.place(buy("BTC/USDT:USDT"))
    assert ack.error is ErrorCode.INVALID_STOPS and "closed immediately" in ack.message
    assert fake.positions == {}


async def test_rate_limit_is_retried_with_the_same_client_order_id() -> None:
    fake = FakeExchange()
    c = await connected(fake)
    fake.fail["create_order"] = [ccxt.RateLimitExceeded("429"), ccxt.RateLimitExceeded("429")]
    ack = await c.place(buy())
    assert ack.ok
    tags = {call[5].get("clientOrderId") for call in fake.created[:3]}
    assert len(tags) == 1  # all attempts carried the same id
    assert sum(1 for t in fake.trades if t["side"] == "buy") == 1


async def test_timeout_after_execution_is_found_not_resent() -> None:
    fake = FakeExchange()
    c = await connected(fake)
    original = fake.create_order

    async def executes_then_times_out(*args: object, **kwargs: object) -> dict[str, object]:
        await original(*args, **kwargs)  # type: ignore[arg-type]
        fake.create_order = original  # type: ignore[method-assign]
        raise ccxt.RequestTimeout("binance GET timed out")

    fake.create_order = executes_then_times_out  # type: ignore[method-assign]
    ack = await c.place(buy())
    assert ack.ok and ack.status is OrderStatus.FILLED
    assert sum(1 for t in fake.trades if t["side"] == "buy") == 1


async def test_timeout_with_nothing_at_exchange_raises() -> None:
    fake = FakeExchange()
    c = await connected(fake)
    fake.fail["create_order"] = [ccxt.RequestTimeout("timed out")]
    with pytest.raises(ConnectionLost, match="nothing was found"):
        await c.place(buy())


async def test_stopped_out_position_is_not_closed_again() -> None:
    fake = FakeExchange()
    c = await connected(fake, market_type="swap")
    await c.place(buy("BTC/USDT:USDT", stop_loss=Decimal("59000")))
    fake.move_price("BTC/USDT:USDT", 58900.0)  # exchange triggers the stop
    sent = len(fake.created)
    ack = await c.close("BTC/USDT:USDT")
    assert ack.error is ErrorCode.NOT_FOUND
    assert len(fake.created) == sent


async def test_pending_entry_gets_its_stop_when_it_fills() -> None:
    fake = FakeExchange()
    c = await connected(fake)
    ack = await c.place(buy(type=OrderType.LIMIT, price=Decimal("59500"), stop_loss=Decimal("58500")))
    assert ack.status is OrderStatus.WORKING
    fake.move_price("BTC/USDT", 59400.0)  # limit fills
    (pos,) = await c.positions()
    assert pos.stop_loss == Decimal("58500")
    assert any(o["triggerPrice"] == 58500.0 and o["status"] == "open" for o in fake.orders.values())


# ---------------------------------------------------------------- data


async def test_bars_paginate_and_drop_the_forming_bar() -> None:
    fake = FakeExchange()
    hour = 3600_000
    start_ms = NOW_MS - 800 * hour
    fake.ohlcv[("BTC/USDT", "1h")] = [
        [start_ms + i * hour, 60000.0, 60100.0, 59900.0, 60050.0, 12.5] for i in range(801)
    ]  # last row is the forming hour
    c = await connected(fake)
    bars = await c.get_bars("BTC/USDT", Timeframe.H1, NOW - timedelta(hours=800), NOW + timedelta(hours=1))
    assert len(bars) == 800  # two pages of 500 and 300; forming bar dropped
    assert bars[-1].ts_close == NOW
    assert bars[0].real_volume == Decimal("12.5")


async def test_funding_open_interest_and_peg() -> None:
    fake = FakeExchange()
    c = await connected(fake, market_type="swap")
    f = await c.funding("BTC/USDT:USDT")
    assert f.rate == Decimal("0.0001") and f.interval_hours == 8 and f.next_time is not None
    assert await c.open_interest("BTC/USDT:USDT") == Decimal("81234.5")
    assert len(await c.funding_rate_history("BTC/USDT:USDT", NOW - timedelta(days=1))) == 2
    peg = await c.stablecoin_peg()
    assert not peg.warning
    fake.prices["USDC/USDT"] = (1.0099, 1.0101)  # USDT worth about $0.99
    peg = await c.stablecoin_peg()
    assert peg.warning and "Warning" in peg.message


async def test_account_equity_includes_coins() -> None:
    fake = FakeExchange()
    fake.balance["ETH"] = 2.0
    c = await connected(fake)
    acct = await c.account()
    assert acct.currency == "USDT" and acct.balance == Decimal("10000.0")
    assert acct.equity == Decimal("16000.0")
