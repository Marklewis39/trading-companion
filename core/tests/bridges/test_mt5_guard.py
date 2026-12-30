"""The list of closing times for the MT5 trade guard: only the bot's own, open, clock-bound trades may be on it."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.autopilot import Job
from app.bridges.mt5_guard import TradeGuard
from app.connectors.mt5.connector import Mt5Settings
from app.domain import Timeframe
from app.execution import OrderState

SIGNAL = datetime(2026, 12, 29, 15, 15, tzinfo=UTC)
CLOSE = int(datetime(2026, 12, 29, 21, 0, tzinfo=UTC).timestamp())  # 16:00 New York in winter
ROBOT = Path(__file__).parents[3] / "bridges" / "mt5" / "MQL5" / "Experts" / "TradeGuard.mq5"


def order(**change: Any) -> SimpleNamespace:
    o: dict[str, Any] = {
        "paper": False, "state": OrderState.FILLED, "position_id": "11", "strategy_id": "s6_orb",
        "intent": SimpleNamespace(symbol="USA500"), "timeframe": Timeframe.M15, "signal_bar_close": SIGNAL,
        "created_at": SIGNAL,
    }  # fmt: skip
    return SimpleNamespace(**(o | change))


def guard(folder: Path, *orders: SimpleNamespace) -> TradeGuard:
    jobs = [Job("s6_orb", "US500", Timeframe.M15), Job("s4_connors_rsi2", "USA500", Timeframe.D1)]
    engine = SimpleNamespace(orders=dict(enumerate(orders)))
    return TradeGuard(SimpleNamespace(jobs=jobs, plans=SimpleNamespace(engine=engine)), "7", folder)  # type: ignore[arg-type]


def test_only_open_trades_with_a_closing_time_are_listed(tmp_path: Path) -> None:
    g = guard(
        tmp_path,
        order(),
        order(position_id="12", paper=True),
        order(position_id="13", state=OrderState.CLOSED),
        order(position_id=None),
        order(position_id="14", strategy_id=None),  # the user's own trade
        order(position_id="15", strategy_id="s4_connors_rsi2", timeframe=Timeframe.D1),  # prices end it
        order(position_id="16", intent=SimpleNamespace(symbol="XAUUSD")),  # not switched on there
    )
    g.step()
    file = tmp_path / "guard_7.txt"
    assert file.read_text(encoding="utf-8") == f"TC-GUARD 1\n11|USA500|{CLOSE}\nEND\n"

    g.autopilot.jobs.clear()  # the app would not close it any more either
    g.step()
    assert file.read_text(encoding="utf-8") == "TC-GUARD 1\nEND\n"


def test_the_file_is_written_again_only_when_needed(tmp_path: Path) -> None:
    g = guard(tmp_path, order())
    g.step()
    file = tmp_path / "guard_7.txt"
    file.write_text("untouched", encoding="utf-8")
    g.step()
    assert file.read_text(encoding="utf-8") == "untouched"
    file.unlink()
    g.step()
    assert file.exists()


def test_the_robot_can_only_close_the_apps_own_demo_trades() -> None:
    code = re.sub(r"//.*", "", ROBOT.read_text(encoding="utf-8"))
    assert int(re.findall(r"#define MAGIC (\d+)", code)[0]) == Mt5Settings().magic
    assert "ACCOUNT_TRADE_MODE_DEMO" in code
    calls = set(re.findall(r"g_trade\.(\w+)", code))
    assert calls == {"SetExpertMagicNumber", "SetDeviationInPoints", "SetTypeFillingBySymbol", "PositionClose",
                     "ResultRetcode", "ResultRetcodeDescription"}  # fmt: skip
    assert not re.search(r"OrderSend|#import|WebRequest", code)
