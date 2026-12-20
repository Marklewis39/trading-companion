from __future__ import annotations

import pytest

from app.connectors.mt5 import Mt5Connector


@pytest.fixture(autouse=True)
def one_process_per_test(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests "kill" the app without a clean disconnect; the next process then owns the MT5 connection."""
    connect = Mt5Connector.connect

    async def new_process(self: Mt5Connector) -> None:
        Mt5Connector._active = None
        await connect(self)

    monkeypatch.setattr(Mt5Connector, "connect", new_process)
    monkeypatch.setattr(Mt5Connector, "_active", None)
