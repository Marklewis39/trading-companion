"""Behaviour every connector must show (T02 conformance suite).

Usage: subclass ``ConnectorConformance`` in a ``test_*.py`` file and provide a ``connector`` fixture that
yields a connected connector with a live price for ``symbol`` while its market is open.

Live connectors (MT5, ccxt) run this ONLY against demo/testnet accounts: it places and closes orders.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal

import pytest

from app.connectors import Capability, Connector
from app.domain import (
    DealKind,
    ErrorCode,
    OrderIntent,
    OrderStatus,
    OrderType,
    Side,
    SymbolSpec,
    price_round,
)

EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
FAR = datetime(2100, 1, 1, tzinfo=UTC)


class ConnectorConformance:
    symbol: str = "EURUSD"

    @pytest.fixture
    async def connector(self) -> AsyncIterator[Connector]:
        raise NotImplementedError("subclasses provide a connected connector")
        yield  # pragma: no cover

    # ---------------------------------------------------------------- helpers

    async def _spec(self, c: Connector) -> SymbolSpec:
        return next(s for s in await c.list_symbols() if s.symbol == self.symbol)

    async def _bracket(self, c: Connector, side: Side) -> tuple[Decimal, Decimal, Decimal]:
        """(distance, stop, target) about 0.5% away from the current price."""
        spec = await self._spec(c)
        q = await c.quote(self.symbol)
        dist = max(
            price_round(q.ask * Decimal("0.005"), spec.tick_size), spec.point * spec.stops_level_points * 2
        )
        if side is Side.BUY:
            return dist, price_round(q.bid - dist, spec.tick_size), price_round(q.bid + dist, spec.tick_size)
        return dist, price_round(q.ask + dist, spec.tick_size), price_round(q.ask - dist, spec.tick_size)

    async def _lots(self, c: Connector, multiple: int = 1) -> Decimal:
        """Smallest valid size that also clears the minimum order value (crypto: about $5), times multiple."""
        spec = await self._spec(c)
        lots = spec.lot_min
        if spec.min_notional:
            q = await c.quote(self.symbol)
            need = spec.min_notional * Decimal("1.2") / (q.ask * spec.contract_size)
            lots = max(lots, (need / spec.lot_step).to_integral_value(rounding=ROUND_CEILING) * spec.lot_step)
        return lots * multiple

    def _need(self, c: Connector, cap: Capability) -> None:
        if cap not in c.capabilities:
            pytest.skip(f"connector lacks {cap}")

    # ---------------------------------------------------------------- tests

    async def test_is_a_connector(self, connector: Connector) -> None:
        assert isinstance(connector, Connector)
        assert connector.connected

    async def test_declares_core_capabilities(self, connector: Connector) -> None:
        caps = connector.capabilities
        assert Capability.MARKET_DATA in caps
        if Capability.TRADING in caps:
            assert (Capability.HEDGING in caps) != (Capability.NETTING in caps)

    async def test_symbol_spec_is_complete(self, connector: Connector) -> None:
        spec = await self._spec(connector)
        assert spec.canonical
        assert spec.lot_min <= spec.lot_max
        assert spec.tick_size > 0 and spec.tick_value > 0

    async def test_account_is_sane(self, connector: Connector) -> None:
        a = await connector.account()
        assert a.equity > 0
        assert len(a.currency) >= 3

    async def test_quote_has_bid_below_ask(self, connector: Connector) -> None:
        q = await connector.quote(self.symbol)
        assert q.ask >= q.bid > 0

    async def test_market_order_opens_position_with_stops(self, connector: Connector) -> None:
        self._need(connector, Capability.TRADING)
        _, sl, tp = await self._bracket(connector, Side.BUY)
        ack = await connector.place(
            OrderIntent(
                symbol=self.symbol,
                side=Side.BUY,
                lots=await self._lots(connector),
                stop_loss=sl,
                take_profit=tp,
            )
        )
        assert ack.ok and ack.status is OrderStatus.FILLED, ack.message
        pos = next(p for p in await connector.positions() if p.id == ack.position_id)
        assert pos.stop_loss == sl and pos.take_profit == tp
        await connector.close(pos.id)

    async def test_duplicate_client_order_id_is_not_sent_twice(self, connector: Connector) -> None:
        self._need(connector, Capability.TRADING)
        _, sl, _ = await self._bracket(connector, Side.BUY)
        intent = OrderIntent(
            symbol=self.symbol, side=Side.BUY, lots=await self._lots(connector), stop_loss=sl
        )
        before = len(await connector.positions())
        first = await connector.place(intent)
        second = await connector.place(intent)
        assert first.ok and not first.duplicate
        assert second.duplicate and second.position_id == first.position_id
        assert len(await connector.positions()) == before + 1
        assert first.position_id is not None
        await connector.close(first.position_id)

    async def test_invalid_volume_is_rejected(self, connector: Connector) -> None:
        self._need(connector, Capability.TRADING)
        spec = await self._spec(connector)
        ack = await connector.place(
            OrderIntent(
                symbol=self.symbol, side=Side.BUY, lots=await self._lots(connector) + spec.lot_step / 2
            )
        )
        assert ack.error is ErrorCode.INVALID_VOLUME

    async def test_stop_on_wrong_side_is_rejected(self, connector: Connector) -> None:
        self._need(connector, Capability.TRADING)
        _, sl, tp = await self._bracket(connector, Side.BUY)
        ack = await connector.place(
            OrderIntent(
                symbol=self.symbol,
                side=Side.BUY,
                lots=await self._lots(connector),
                stop_loss=tp,
                take_profit=sl,
            )
        )
        assert ack.error is ErrorCode.INVALID_STOPS

    async def test_modify_then_partial_and_full_close(self, connector: Connector) -> None:
        self._need(connector, Capability.TRADING)
        spec = await self._spec(connector)
        dist, sl, _ = await self._bracket(connector, Side.BUY)
        partial = Capability.PARTIAL_CLOSE in connector.capabilities
        base = await self._lots(connector)
        lots = base * 2 if partial else base
        ack = await connector.place(OrderIntent(symbol=self.symbol, side=Side.BUY, lots=lots, stop_loss=sl))
        assert ack.ok and ack.position_id
        pid = ack.position_id

        if Capability.MODIFY_SLTP in connector.capabilities:
            tighter = price_round(sl + dist / 2, spec.tick_size)
            m = await connector.modify(pid, stop_loss=tighter)
            assert m.ok, m.message
            pos = next(p for p in await connector.positions() if p.id == pid)
            assert pos.stop_loss == tighter

        if partial:
            c1 = await connector.close(pid, base)
            assert c1.ok, c1.message
            pos = next(p for p in await connector.positions() if p.id == pid)
            assert pos.lots == base

        c2 = await connector.close(pid)
        assert c2.ok, c2.message
        assert all(p.id != pid for p in await connector.positions())
        if Capability.ACCOUNT_HISTORY in connector.capabilities:
            exits = [d for d in await connector.history(EPOCH, FAR) if d.position_id == pid]
            assert any(d.kind is DealKind.EXIT for d in exits)

    async def test_pending_order_can_be_cancelled(self, connector: Connector) -> None:
        self._need(connector, Capability.TRADING)
        spec = await self._spec(connector)
        dist, _, _ = await self._bracket(connector, Side.BUY)
        q = await connector.quote(self.symbol)
        price = price_round(q.bid - dist, spec.tick_size)
        ack = await connector.place(
            OrderIntent(
                symbol=self.symbol,
                side=Side.BUY,
                type=OrderType.LIMIT,
                lots=await self._lots(connector),
                price=price,
                stop_loss=price_round(price - dist, spec.tick_size),
            )
        )
        assert ack.status is OrderStatus.WORKING and ack.order_id
        assert any(o.id == ack.order_id for o in await connector.orders())
        c = await connector.cancel(ack.order_id)
        assert c.status is OrderStatus.CANCELLED
        assert all(o.id != ack.order_id for o in await connector.orders())

    async def test_unknown_position_close_is_not_found(self, connector: Connector) -> None:
        self._need(connector, Capability.TRADING)
        ack = await connector.close("does-not-exist")
        assert ack.error is ErrorCode.NOT_FOUND
