"""First-run setup (T23): onboarding answers, where prices come from, the small-account check and the typed
confirmation needed before the bot may trade real money."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from app.analysis.indicators.functions import atr
from app.connectors.base import Connector
from app.domain import AssetClass, Timeframe
from app.domain.base import MutableDomainModel
from app.domain.sizing import money_at_risk
from app.execution.permissions import PAPER_DAYS_FOR_AUTO

GO_LIVE_PHRASE = "I ACCEPT THE RISK"
# T30: beginners practise on paper for 14 days after setup; this typed phrase skips the wait (T23 style).
BEGINNER_PAPER_DAYS = 14
BEGINNER_EARLY_PHRASE = "I ACCEPT THE RISK BEFORE 14 DAYS"
SKILL_LABEL = {"new": "Beginner", "some": "Intermediate", "experienced": "Experienced"}

# Default risk per trade by experience (fraction of capital): beginners start smaller.
DEFAULT_RISK = {"new": Decimal("0.0025"), "some": Decimal("0.005"), "experienced": Decimal("0.005")}

# Onboarding market choices -> symbols to watch (broker suffixes such as ".m" are matched automatically).
WATCH = {
    "gold": ["XAUUSD"],
    "forex": ["EURUSD", "GBPUSD", "USDJPY"],
    "indices": ["US30", "US500", "NAS100"],
    "crypto": ["BTCUSD", "ETHUSD"],
    "stocks": [],
}
DEFAULT_WATCH = ["XAUUSD", "EURUSD", "GBPUSD", "US30", "BTCUSD"]


def watchlist(markets: list[str]) -> list[str]:
    out = [s for m in markets for s in WATCH.get(m, [])]
    return out or DEFAULT_WATCH


# Strategy timeframe from how often the user can look at charts (course review V2/V4).
TIMEFRAME_FOR_CHECKS = {"daily": "D1", "few": "H4", "often": "H1"}


class Onboarding(MutableDomainModel):
    done: bool = False
    risk_statement_accepted: bool = False
    experience: Literal["new", "some", "experienced"] | None = None
    check_frequency: Literal["daily", "few", "often"] | None = None
    markets: list[Literal["gold", "forex", "indices", "crypto", "stocks"]] = Field(default_factory=list)
    # "Is this money you could lose entirely without affecting rent, food or emergencies?"
    risk_capital_ok: bool | None = None
    # where prices come from: "mt5" = a MetaTrader 5 terminal on this PC, "demo" = made-up practice prices,
    # anything else = an entry of app.platforms.PLATFORMS with its answers in ``platform_settings``
    platform: str = Field(default="demo", max_length=20)
    platform_settings: dict[str, str] = Field(default_factory=dict)
    mt5_terminal: str | None = Field(default=None, max_length=400)
    trading_plan: dict[str, Any] = Field(default_factory=dict)  # the user's own rules (T12); {} = none
    completed_at: datetime | None = None
    demo_strategies: bool = False  # strategies that are not approved may trade a connected DEMO account

    def paper_days_left(self, now: datetime) -> int:
        """Beginners: days of paper practice left before real money (0 for other levels or once done)."""
        if self.experience != "new" or self.completed_at is None:
            return 0 if self.experience != "new" else BEGINNER_PAPER_DAYS
        left = self.completed_at + timedelta(days=BEGINNER_PAPER_DAYS) - now
        return max(0, -(-int(left.total_seconds()) // 86400))

    def fast_trading_ok(self, paper_started: datetime | None, now: datetime) -> bool:
        """Trades on 1 to 15 minute candles: only for experienced users after 30 days of paper trading."""
        practised = paper_started is not None and now - paper_started >= timedelta(days=PAPER_DAYS_FOR_AUTO)
        return self.experience == "experienced" and practised

    @property
    def live_locked(self) -> bool:
        """Real-money trading stays locked until the user confirms the money is risk capital."""
        return self.risk_capital_ok is not True


class SetupStore:
    def __init__(self, path: Path | str) -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("create table if not exists setup (id integer primary key check (id = 1), body text)")
        row = self.db.execute("select body from setup where id = 1").fetchone()
        self.state = Onboarding.model_validate_json(row[0]) if row else Onboarding()

    def save(self) -> None:
        with self.db:
            self.db.execute(
                "insert into setup values (1, ?) on conflict(id) do update set body = excluded.body",
                (self.state.model_dump_json(),),
            )


def small_account_check(
    specs: list[Any], bars_by_symbol: dict[str, list[Any]], capital: Decimal, risk: Decimal, currency: str
) -> list[dict[str, Any]]:
    """For each symbol: money lost at the SMALLEST lot with a typical stop (2 x hourly ATR) versus the money the
    risk limit allows. When the smallest trade already risks more, the user learns it now, not from refusals."""
    allowed = capital * risk
    out = []
    for spec in specs:
        bars = [b for b in bars_by_symbol.get(spec.symbol, []) if b.complete][-200:]
        if len(bars) < 30:
            continue
        a = atr([float(b.high) for b in bars], [float(b.low) for b in bars], [float(b.close) for b in bars])
        typical = Decimal(str(round(float(a[-1]) * 2, 10)))
        entry = bars[-1].close
        try:
            min_risk = money_at_risk(spec, spec.lot_min, entry, entry - typical, currency)
        except (KeyError, ValueError):
            continue  # needs a currency rate we do not have yet
        out.append(
            {
                "symbol": spec.symbol,
                "min_lots": str(spec.lot_min),
                "typical_stop": str(typical.quantize(spec.tick_size)),
                "min_risk": str(min_risk.quantize(Decimal("0.01"))),
                "allowed_risk": str(allowed.quantize(Decimal("0.01"))),
                "ok": min_risk <= allowed,
            }
        )
    return out


async def bars_for_check(conn: Connector, symbols: list[str], now: datetime) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {}
    for s in symbols:
        try:
            out[s] = await conn.get_bars(s, Timeframe.H1, now - timedelta(days=20), now)
        except Exception:
            out[s] = []
    return out


def cent_account_hint(balance: Decimal, asset_classes: set[AssetClass]) -> str | None:
    if balance < 500 and asset_classes & {AssetClass.FX, AssetClass.METAL}:
        return (
            "With less than about $500, even the smallest trade can risk more than your limit. A cent account "
            "(prices and lots 100x smaller) or paper trading lets you follow your plan with real discipline."
        )
    return None
