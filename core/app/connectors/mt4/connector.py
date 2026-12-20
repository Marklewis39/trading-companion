"""MetaTrader 4 (T04): the MT5 connector's logic over the file bridge. See ``bridge.py``."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

from app.domain import Bar, SymbolSpec, Timeframe

from ..errors import ConnectorError
from ..mt5 import mapping as m
from ..mt5.connector import Mt5Connector, Mt5Settings
from ..registry import register
from .bridge import Bridge, Mt4Api


@register("mt4")
class Mt4Connector(Mt5Connector):
    name = "mt4"
    product = "MetaTrader 4"
    trading_off = (
        "Automated trading is switched off in MetaTrader 4. Click 'AutoTrading' in its toolbar so it turns green, and "
        "tick 'Allow live trading' in the TradeBridge settings on the chart (F7)."
    )

    def __init__(
        self,
        settings: Mt5Settings | None = None,
        *,
        bridge: Bridge | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._bridge_api = Mt4Api(bridge)
        super().__init__(settings, api=self._bridge_api, now=now)

    async def connect(self) -> None:
        try:
            await super().connect()
        except ConnectorError:
            if not self._connected and self._executor is not None:
                await self._teardown()
            raise

    def remember(self, client_order_ids: Iterable[str]) -> None:
        ids = list(client_order_ids)
        super().remember(ids)
        self._bridge_api.remember(m.order_tag(c) for c in ids)

    async def get_bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> list[Bar]:
        # an answer is one small file, so ask for a few thousand candles at a time
        out: list[Bar] = []
        step = timeframe.delta * 5000
        while start < end:
            out += await super().get_bars(symbol, timeframe, start, min(end, start + step))
            start += step
        return out

    def _bar(self, r: Any, ts: datetime, timeframe: Timeframe, spec: SymbolSpec) -> Bar | None:
        bar = super()._bar(r, ts, timeframe, spec)
        return bar.model_copy(update={"spread": None}) if bar is not None else None  # MT4 does not keep it
