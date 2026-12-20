# How to write a connector

A connector lets the core talk to one broker or exchange. The interface is in `core/app/connectors/base.py`.

## 1. Implement the `Connector` protocol
Create `core/app/connectors/<name>/` and implement every method of `Connector`:
- connect/disconnect;
- symbols, bars, quotes, quote stream;
- account, positions, orders;
- place, modify, cancel, close;
- history.

Declare honestly what the platform supports in `capabilities` (e.g. `NETTING` vs `HEDGING`, `PARTIAL_CLOSE`).

## 2. Rules every connector must follow
| Rule | Why |
|---|---|
| Money and prices are `Decimal`, times are UTC-aware | Float rounding and broker server time (GMT+2/+3) cause silent errors |
| Read `SymbolSpec` from the platform (tick size/value, lot step, stops level, margin); never hard-code it | Brokers differ (`XAUUSD.m`, cent accounts, contract sizes) |
| `place` is idempotent on `client_order_id`: a repeat returns the first ack with `duplicate=True` | Network retries must never double a position |
| Map native errors to `app.connectors.errors` / `ErrorCode` | The UI explains errors in plain language |
| Business rejections return an `OrderAck` with `error`; connectivity problems raise `ConnectorError` | Callers handle "your stop is too close" differently from "connection lost" |
| `modify(None)` means "leave unchanged"; there is no way to remove a stop | Safety rule from the risk manager |
| Never withdraw or transfer funds; ask only for trade-only API keys | ARCHITECTURE §6 |
| Wrap flaky calls with `call_with_reconnect` (1 s → 60 s back-off) | Only `ConnectionLost` and `RateLimited` are retried |

## 3. Register it
```python
from app.connectors.registry import register

@register("mt5")
class Mt5Connector: ...
```
Then import the package in `app/connectors/__init__.py`. Guard optional imports, e.g. `MetaTrader5` exists only on Windows.

To let the user choose it in the app, add one `PLATFORMS` entry in `app/platforms.py`: setup steps, key names and a connect
function. Helpers to reuse: `app/connectors/candles.py` (`CandleStore`: remembers finished candles and waits when the
server limits requests) and `JsonSocket` (questions and answers over one WebSocket, used by Deriv and cTrader).

## 4. Pass the conformance suite
```python
# core/tests/connectors/test_mt5.py
import pytest
from tests.connectors.conformance import ConnectorConformance

@pytest.mark.mt5
class TestMt5Conformance(ConnectorConformance):
    symbol = "EURUSD"          # the broker's own name, suffix included

    @pytest.fixture
    async def connector(self):
        c = Mt5Connector(...)  # DEMO account only: the suite places and closes orders
        await c.connect()
        yield c
        await c.disconnect()
```
Run the suite with `pytest -m mt5` while the terminal is open and the market is open.

## Paper broker: what it simulates and what it simplifies
`app/connectors/paper` is the reference implementation and the engine for paper trading and backtests.

**Simulated**
- bid/ask from bid bars plus spread;
- adverse slippage on market and stop fills;
- gap fills: limits fill at the better price, stops at the worse;
- stop assumed hit first when a bar touches both stop and target;
- commission per lot per side;
- swaps at 17:00 New York (triple on the configured weekday; money or points mode);
- perpetual funding every 8 h;
- margin with an optional account-leverage cap;
- stop-out of the worst position below the stop-out level;
- netting or hedging accounts;
- idempotency;
- persistence in SQLite.

**Simplified (conservative where possible)**
- A position opened inside a bar is checked only against its stop for the rest of that bar, not its target.
- Stop-out is checked at bar close, not at the bar's worst price.
- Margin for hedged pairs is not reduced.
- Swaps are booked to the balance as they happen. (MT5 accumulates them on the position; the equity effect is the same.)
