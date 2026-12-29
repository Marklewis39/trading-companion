from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.bridges.mt5_panel import WIDTH, ChartPanel, Test, lines, saved_tests, suits, wrap
from app.domain import Timeframe

AT = datetime(2026, 12, 29, 9, 5, tzinfo=UTC)
READ: dict[str, Any] = {
    "symbol": "USA500", "market": "USA500 is ranging on the 4-hour chart.", "chart": ["Support 7,415: price turned here 4 times"],
    "regimes": {"M15": ["range"], "D1": ["trend_up", "trend"]},
    "strategies": {"verdict": "none", "reason": "No strategy has a setup right now."},
}  # fmt: skip


def bt(strategy: str, tf: str, n: int, each: float, symbol: str = "US500") -> Test:
    return Test(strategy, symbol, tf, n, 0.5, each)


def texts(tests: list[Test], **read: Any) -> str:
    return "\n".join(f"{a}|{b}" for a, b in lines("USA500", "M15", READ | read, tests, [], "auto", None, AT))


def test_only_a_strategy_that_did_well_in_tests_is_put_first() -> None:
    from app.domain.symbols import canonical_symbol

    us500 = canonical_symbol("USA500")
    good = bt("s4_connors_rsi2", "D1", 80, 0.12, us500)
    few = bt("s2_tsmom", "D1", 9, 0.90, us500)
    other = bt("s14_late_day_momentum", "M30", 200, 0.5, canonical_symbol("XAUUSD"))
    said = texts([few, other, good])
    assert (
        "g|Best tested: Connors RSI(2) dip buying (D1): 80 trades, 50% won, +0.12R each after costs" in said
    )
    assert "m|Time-series momentum (D1): 9 trades" in said, "nine trades prove nothing"
    assert "Late-day" not in said and "No good trade now" in said
    assert "None that fits this market has a good test result." in texts([few])
    assert "None that fits" in texts([])


def test_a_strategy_made_for_another_market_state_is_left_out() -> None:
    assert not suits("s5_bollinger_range", ["trend_up", "trend"]) and suits("s5_bollinger_range", ["range"])
    assert suits("s5_bollinger_range", None), "a timeframe that was not read rules nothing out"
    assert suits("s4_connors_rsi2", ["trend_up", "trend"])


def test_an_idea_is_never_called_proven() -> None:
    said = texts([], strategies={"verdict": "trade", "reason": "1 strategy (1 independent family) says buy."})
    assert (
        "w|1 strategy (1 independent family) says buy. Not a proven signal" in said
        and "No good trade" not in said
    )


def test_saved_tests_reads_the_newest_and_skips_what_it_cannot_read(tmp_path: Path) -> None:
    def save(name: str, trades: int, age: int, symbols: list[str]) -> None:
        f = tmp_path / name
        f.write_text(json.dumps({"strategies": [{"id": "s6_orb"}], "symbols": symbols, "timeframe": "M15",
                                 "metrics": {"trades": trades, "win_rate": 0.4, "expectancy_r": None}}))  # fmt: skip
        os.utime(f, (1000 - age, 1000 - age))

    save("new.json", 50, 0, ["USA500"])
    save("a_old.json", 20, 100, ["USA500"])
    save("two.json", 70, 0, ["USA500", "USA30"])
    (tmp_path / "broken.json").write_text("{")
    (t,) = saved_tests(tmp_path)
    assert t.trades == 50 and t.each == 0 and not t.good


def test_every_line_fits_an_mt5_label() -> None:
    rows = wrap([("n", "word " * 60), ("h", "A\nB")]).split("\n")
    assert all(r[1] == "|" and len(r) <= WIDTH + 2 <= 63 for r in rows) and rows[-1] == "h|A B"


class Plans:
    def __init__(self, folder: Path) -> None:
        self.now, self.asked = AT, [tuple[str, Timeframe]()][:0]
        self.engine = SimpleNamespace(data_dir=folder)
        self.fail = False

    def clock(self) -> datetime:
        return self.now

    async def analysis(self, symbol: str, tf: Timeframe) -> dict[str, Any]:
        self.asked.append((symbol, tf))
        if self.fail:
            raise ValueError("no history")
        return READ

    def news_block(self, _: str) -> str | None:
        return None

    def next_event(self, _: str, high_only: bool = False) -> None:
        return None


async def test_a_chart_is_read_once_per_candle_and_never_when_strategies_act(tmp_path: Path) -> None:
    plans = Plans(tmp_path)
    jobs = [{"symbol": "USA500", "name": "Opening-range breakout", "timeframe": "M15", "last": "No signal."}]
    pilot = SimpleNamespace(view=lambda: {"running": jobs, "demo": {"mode": "auto"}})
    p = ChartPanel(plans, pilot, "123", folder=tmp_path, wall=lambda: 1000.0)  # type: ignore[arg-type]
    ask, panel = tmp_path / "ask_123_USA500_M15.txt", tmp_path / "panel_123_USA500_M15.txt"

    def fresh(age: float = 0) -> None:
        ask.write_text("USA500|M15")
        os.utime(ask, (1000 - age, 1000 - age))

    fresh()
    (tmp_path / "ask_999_USA500_M15.txt").write_text("USA500|M15")  # another account's terminal
    plans.now = AT.replace(minute=0, second=5)
    await p.step()
    assert not plans.asked and "Reading this chart" in panel.read_text(), "the strategies act now"
    plans.now = AT
    await p.step()
    await p.step()
    assert plans.asked == [("USA500", Timeframe.M15)]
    body = panel.read_text(encoding="utf-8")
    assert (
        body.startswith("1000\n")
        and "h|THE BOT ON THIS MARKET (auto mode)" in body
        and "breakout (M15): No signal." in body
    )
    plans.now, plans.fail = AT.replace(minute=16), True
    await p.step()
    await p.step()
    assert len(plans.asked) == 2 and "cannot be read: no history" in panel.read_text(), (
        "a failure waits for a new candle"
    )

    fresh(age=60)  # the chart was closed
    await p.step()
    assert not ask.exists() and not panel.exists() and (tmp_path / "ask_999_USA500_M15.txt").exists()
    (tmp_path / "ask_123_USA500_W1.txt").write_text("USA500|W1")
    os.utime(tmp_path / "ask_123_USA500_W1.txt", (1000, 1000))
    await p.step()
    assert "does not read W1" in (tmp_path / "panel_123_USA500_W1.txt").read_text()
