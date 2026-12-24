"""MetaTrader 4 (T04): the shared connector tests over the real file bridge, and what makes MT4 different."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.connectors import Connector
from app.connectors.errors import ConnectionLost, UnknownError
from app.connectors.mt4 import Bridge, Mt4Connector, bridge
from app.connectors.mt4.bridge import ea_source, install
from app.connectors.mt5 import mapping as m
from app.domain import CloseReason, DealKind, ErrorCode, OrderIntent, Side, Timeframe
from tests.connectors.conformance import ConnectorConformance
from tests.connectors.fake_mt4 import FakeMt4
from tests.connectors.fake_mt5 import NOW


@pytest.fixture
async def pair(tmp_path: Path) -> AsyncIterator[tuple[Mt4Connector, FakeMt4]]:
    fake = FakeMt4(tmp_path).start()
    c = Mt4Connector(bridge=Bridge(tmp_path), now=lambda: NOW)
    await c.connect()
    yield c, fake
    await c.disconnect()
    fake.stop()


def buy(**kw: Any) -> OrderIntent:
    base = {"symbol": "EURUSD", "side": Side.BUY, "lots": Decimal("0.10"), "stop_loss": Decimal("1.07500")}
    return OrderIntent(**(base | kw))


class TestMt4Conformance(ConnectorConformance):
    @pytest.fixture
    async def connector(self, pair: tuple[Mt4Connector, FakeMt4]) -> Connector:
        return pair[0]


async def test_a_trade_keeps_its_number_and_owner_through_part_closes(
    pair: tuple[Mt4Connector, FakeMt4],
) -> None:
    c, fake = pair
    intent = buy()
    pid = str((await c.place(intent)).position_id)
    for left in ("0.07", "0.04"):
        assert (await c.close(pid, Decimal("0.03"))).ok
        (p,) = await c.positions()
        assert (p.id, p.lots, p.client_order_id) == (pid, Decimal(left), intent.client_order_id)
    assert (await c.modify(pid, stop_loss=Decimal("1.07600"))).ok
    (ticket,) = fake.open
    assert ticket != int(pid)
    fresh = Mt4Connector(bridge=Bridge(fake.dir.parent), now=lambda: NOW)  # after a restart of the app
    await c.disconnect()
    await fresh.connect()
    fresh.remember([intent.client_order_id])
    (p,) = await fresh.positions()
    assert p.id == pid and p.client_order_id == intent.client_order_id and p.origin == "app"
    fake.finish(ticket, 0.04, 1.076, "[sl]")
    deals = await fresh.history(NOW - timedelta(days=1), NOW + timedelta(days=1))
    assert {d.position_id for d in deals} == {pid}
    assert [d.lots for d in deals if d.kind is DealKind.ENTRY] == [Decimal("0.1")]
    out = [d for d in deals if d.kind is DealKind.EXIT]
    assert len(out) == 3 and out[-1].reason is CloseReason.STOP_LOSS
    await fresh.disconnect()


async def test_a_lost_answer_never_opens_a_second_trade(
    pair: tuple[Mt4Connector, FakeMt4], monkeypatch: Any
) -> None:
    c, fake = pair
    ask = Bridge.ask
    monkeypatch.setattr(Bridge, "ask", lambda self, cmd, *, timeout=10.0, **a: ask(self, cmd, timeout=3, **a))
    fake.silent_after = "OPEN"
    ack = await c.place(buy())
    assert ack.ok and ack.position_id and len(fake.open) == 1 and len(fake.sends) == 1


async def test_an_old_question_is_dropped_not_carried_out_later(tmp_path: Path) -> None:
    fake = FakeMt4(tmp_path)
    fake.beat()  # MetaTrader is frozen: alive a moment ago, but nothing answers
    c = Mt4Connector(bridge=Bridge(tmp_path), now=lambda: NOW)
    b = c._bridge_api.bridge
    b.find()
    with pytest.raises(ConnectionLost, match="did not answer"):
        b.ask("OPEN", timeout=0.2, symbol="EURUSD")
    assert not list(fake.dir.glob("req_*"))  # taken back
    late = {"cmd": "OPEN", "until": str(int(time.time()) - 1), "type": "0"}
    fake.answer("x", late)
    assert not fake.open and json.loads((fake.dir / "res_x.json").read_text())["code"] == 128


async def test_losing_metatrader_is_noticed_and_it_reconnects(pair: tuple[Mt4Connector, FakeMt4]) -> None:
    c, fake = pair
    ack = await c.place(buy())
    fake.stop()
    with pytest.raises(ConnectionLost):
        await c.account()
    await c.disconnect()
    with pytest.raises(ConnectionLost, match="not running"):
        await c.connect()
    fake.start()
    await c.connect()
    assert [p.id for p in await c.positions()] == [ack.position_id]
    fake.online = False  # the terminal runs, but has no line to the broker
    fake.beat()
    with pytest.raises(ConnectionLost, match="MetaTrader 4"):
        await c.account()


@pytest.mark.parametrize(("kind", "mode"), [(0, "points"), (1, "money"), (2, "money"), (3, "money")])
async def test_every_overnight_fee_type_is_read(
    pair: tuple[Mt4Connector, FakeMt4], monkeypatch: pytest.MonkeyPatch, kind: int, mode: str
) -> None:
    api: Any = pair[0]._api
    real = api.bridge.get
    monkeypatch.setattr(api.bridge, "get", lambda *a, **kw: [r | {"swap_type": kind} for r in real(*a, **kw)])
    info = api.symbols_get()[0]
    spec = m.symbol_spec(info, account_ccy="USD", leverage=100, price=1.1)
    assert spec.swap_mode.value == mode


async def test_helper_version_and_two_terminals_are_explained(tmp_path: Path) -> None:
    old = FakeMt4(tmp_path, protocol=0).start()
    with pytest.raises(UnknownError, match="older than this app"):
        await Mt4Connector(bridge=Bridge(tmp_path)).connect()
    old.stop()
    both = [FakeMt4(tmp_path).start(), FakeMt4(tmp_path, login=5002).start()]
    with pytest.raises(UnknownError, match="Two MetaTrader 4 accounts"):
        await Mt4Connector(bridge=Bridge(tmp_path)).connect()
    for f in both:
        f.stop()


async def test_refusals_autotrading_and_real_accounts(tmp_path: Path) -> None:
    fake = FakeMt4(tmp_path, trade_mode=2).start()
    c = Mt4Connector(bridge=Bridge(tmp_path), now=lambda: NOW)
    await c.connect()
    assert c.is_real and (await c.place(buy())).error is ErrorCode.PERMISSION_DENIED and not fake.sends
    assert (await c.check(buy())).ok and not fake.sends  # asks, sends nothing
    assert (await c.check(buy(lots=Decimal("9")))).error is ErrorCode.INSUFFICIENT_MARGIN
    fake.trade_mode, fake.algo = 0, False
    fake.beat()
    assert "AutoTrading" in str((await c.place(buy())).message)
    fake.algo, fake.refuse = True, [130, 132]
    fake.beat()
    assert (await c.place(buy())).error is ErrorCode.INVALID_STOPS
    assert (await c.place(buy())).error is ErrorCode.MARKET_CLOSED
    await c.disconnect()
    fake.stop()


async def test_missing_candles_are_downloaded_first(
    pair: tuple[Mt4Connector, FakeMt4], monkeypatch: Any
) -> None:
    c, fake = pair
    monkeypatch.setattr(bridge.time, "sleep", lambda s, real=time.sleep: real(min(s, 0.01)))
    fake.loading = 3
    bars = await c.get_bars("EURUSD", Timeframe.H1, NOW - timedelta(hours=10), NOW)
    assert len(bars) == 10 and bars[0].ts_open == NOW - timedelta(hours=10) and bars[0].spread is None
    assert (await c.forming_bar("EURUSD", Timeframe.H4)) is not None


async def test_price_changes_within_one_second_are_all_seen(pair: tuple[Mt4Connector, FakeMt4]) -> None:
    c, fake = pair
    stamps = []
    for i in range(3):
        fake.bid = 1.08 + i / 100_000
        fake.beat()
        stamps.append((await c.quote("EURUSD")).ts)
    assert stamps == sorted(set(stamps))


def test_the_helper_is_put_into_every_metatrader_4(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    four, five = tmp_path / "four", tmp_path / "five"
    (four / "MQL4" / "Experts").mkdir(parents=True)
    (five / "MQL5" / "Experts").mkdir(parents=True)
    monkeypatch.setattr(bridge, "data_dirs", lambda: {tmp_path / "MT4": four, tmp_path / "MT5": five})
    assert install() == [tmp_path / "MT4"]
    assert (four / "MQL4" / "Experts" / "TradeBridge.mq4").read_bytes() == ea_source().read_bytes()
    text = ea_source().read_text(encoding="utf-8")
    assert f"#define PROTOCOL {bridge.PROTOCOL}" in text
    assert "#import" not in text and "WebRequest" not in text and "Socket" not in text
