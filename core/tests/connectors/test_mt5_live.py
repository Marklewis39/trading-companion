"""Tests against the real MetaTrader 5 terminal on this PC.  Run:  pytest --run-mt5 -m mt5

- Read-only tests run on any logged-in account.
- Trading tests (the conformance suite) run ONLY on a DEMO account, only while the market is open, and
  only if the test symbol has no open position (so netting accounts can't merge into your trades).
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest

from app.connectors import Connector
from app.connectors.errors import AuthFailed, ConnectionLost, MarketClosed
from app.connectors.mt5 import Mt5Connector, Mt5Settings, find_terminals
from app.domain import Timeframe
from tests.connectors.conformance import ConnectorConformance

pytestmark = pytest.mark.mt5
CANONICAL = os.environ.get("MT5_TEST_SYMBOL", "EURUSD")


def _settings() -> Mt5Settings:
    path = os.environ.get("MT5_TERMINAL")
    if not path:
        found = find_terminals()
        path = str(found[0].exe) if found else None
    return Mt5Settings(terminal_path=path)


async def _connect() -> Mt5Connector:
    c = Mt5Connector(_settings())
    try:
        await c.connect()
    except (AuthFailed, ConnectionLost) as e:
        pytest.skip(str(e))
    return c


async def _broker_symbol(c: Mt5Connector) -> str:
    for spec in await c.list_symbols():
        if spec.canonical == CANONICAL:
            return spec.symbol
    pytest.skip(f"{CANONICAL} is not in Market Watch")


@pytest.fixture
async def live() -> AsyncIterator[Mt5Connector]:
    c = await _connect()
    yield c
    await c.disconnect()


async def test_reads_account_and_symbols(live: Mt5Connector) -> None:
    acct = await live.account()
    assert acct.equity >= 0 and len(acct.currency) == 3
    specs = await live.list_symbols()
    assert specs, "Market Watch is empty"
    assert all(s.tick_value > 0 and s.lot_min > 0 for s in specs)


async def test_reads_recent_bars_in_utc(live: Mt5Connector) -> None:
    symbol = await _broker_symbol(live)
    end = datetime.now(UTC)
    bars = await live.get_bars(symbol, Timeframe.H1, end - timedelta(days=10), end)
    assert len(bars) > 24
    assert all(b.ts_close <= end for b in bars)
    assert bars == sorted(bars, key=lambda b: b.ts_open)


async def test_server_clock_is_plausible(live: Mt5Connector) -> None:
    offset = live.clock.offset_at(datetime.now(UTC))
    assert timedelta(hours=-12) <= offset <= timedelta(hours=14)


class TestMt5DemoConformance(ConnectorConformance):
    @pytest.fixture
    async def connector(self) -> AsyncIterator[Connector]:
        c = await _connect()
        try:
            if not c.is_demo:
                pytest.skip("trading tests run only on a DEMO account")
            self.symbol = await _broker_symbol(c)
            try:
                q = await c.quote(self.symbol)
            except MarketClosed:
                pytest.skip("market closed")
            if datetime.now(UTC) - q.ts > timedelta(minutes=5):
                pytest.skip("no fresh prices (market closed?)")
            if any(p.symbol == self.symbol for p in await c.positions()):
                pytest.skip(f"an open {self.symbol} position exists; not touching your trades")
            yield c
        finally:
            await c.disconnect()
