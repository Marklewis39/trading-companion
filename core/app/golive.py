"""Go-live checklist (T26): what must be true before the bot may trade real money by itself.

Six things are checked, not promised: the app looks for the evidence of each one. Auto mode with real money stays
locked until all six are there, and the typed phrase that unlocks Auto on a demo account does not help. Two more rules
apply by themselves from then on: the first 20 real trades risk at most 0.25% each, and the approval monitor sends a
strategy back to paper when its results leave the tested range.

The evidence is kept in ``golive.json`` in the data folder. It is not part of a backup: a restored or copied app has
to show it again.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.domain import AccountState, RiskSettings, Side
from app.execution.engine import START_SMALL_RISK, START_SMALL_TRADES
from app.execution.permissions import PAPER_DAYS_FOR_AUTO
from app.lab.monitor import breach, live_trades
from app.lab.registry import ApprovalStatus
from app.risk import MarketContext, RiskLedger, RiskManager, TradeRequest
from app.risk.manager import RejectCode

if TYPE_CHECKING:
    from app.domain import Quote, SymbolSpec
    from app.execution import ExecutionEngine
    from app.lab.registry import LabRegistry

MIN_PAPER_TRADES = 10  # fewer say nothing about "inside the expected range"


@dataclass(frozen=True)
class Item:
    id: str
    name: str
    done: bool
    detail: str  # what was found, or what to do next

    def view(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "done": self.done, "detail": self.detail}


def broker_of(account: str) -> str:
    """'HFMarketsGlobal-Demo3:123' and 'HFMarketsGlobal-Live1:456' are the same broker."""
    return account.rsplit(":", 1)[0].split("-")[0].strip()


def settings_mark(s: RiskSettings) -> str:
    return hashlib.sha256(s.model_dump_json().encode()).hexdigest()[:16]


def daily_lock_works(settings: RiskSettings, spec: SymbolSpec, quote: Quote) -> bool:
    """With the user's own limits: does a day that loses the limit stop the next trade? On a made-up account."""
    now = quote.ts
    ledger = RiskLedger()
    ledger.state.settings = settings
    rm = RiskManager(ledger)

    def account(equity: Decimal) -> AccountState:
        return AccountState(account_id="check", currency=spec.quote, balance=equity, equity=equity, as_of=now)

    start = Decimal(10_000)
    stop = quote.bid - quote.bid * Decimal("0.003")
    req = TradeRequest(
        symbol=spec.symbol, side=Side.BUY, stop=stop, target=quote.ask + (quote.ask - stop) * 2
    )

    def locked(equity: Decimal) -> bool:
        d = rm.evaluate(req, MarketContext(account=account(equity), spec=spec, quote=quote, now=now))
        return any(r.code is RejectCode.DAILY_LOSS for r in d.reasons)

    if locked(start):
        return False  # it must not lock a day without losses
    return locked(start * (1 - settings.daily_loss_lock) - 1)


class GoLive:
    def __init__(self, engine: ExecutionEngine, lab: Callable[[], LabRegistry], path: Path | None,
                 account: str, clock: Callable[[], datetime], phone: Callable[[], bool] = lambda: False) -> None:  # fmt: skip
        self.engine, self._lab, self.path, self.clock, self.phone = engine, lab, path, clock, phone
        self.broker = broker_of(account)
        self.real = getattr(engine.live, "is_real", False)
        self.proof: dict[str, Any] = {}
        if path is not None and path.exists():
            try:
                self.proof = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                self.proof = {}  # unreadable: everything has to be shown again

    def note(self, key: str, value: Any = None) -> None:
        self.proof[key] = {"at": self.clock().isoformat(), "value": value}
        if self.path is not None:
            self.path.write_text(json.dumps(self.proof, indent=2), encoding="utf-8")

    @property
    def _demo(self) -> str:
        return f"your {self.broker} demo account" if self.broker else "a demo account"

    def _broker_note(self, what: str) -> dict[str, Any] | None:
        hit = self.proof.get(f"{what}:{self.broker}")
        return hit if isinstance(hit, dict) else None

    def demo_test_passed(self) -> None:
        self.note(f"demo_test:{self.broker}")

    def kill_switch_used(self, report: dict[str, Any]) -> None:
        """Counts when it really closed something on this broker's demo account, without a failure."""
        if getattr(self.engine.live, "is_demo", False) and report.get("closed") and not report.get("failed"):
            self.note(f"kill_switch:{self.broker}")

    def limits_reviewed(self) -> None:
        self.note("limits", settings_mark(self.engine.risk.ledger.state.settings))

    # ------------------------------------------------------------ the list

    def items(self) -> list[Item]:
        now = self.clock()
        ok = [a for a in self._lab().approvals() if a.status is ApprovalStatus.APPROVED and a.expires > now]
        names = ", ".join(sorted({f"{a.strategy} ({', '.join(a.symbols)})" for a in ok}))
        out = [Item("approved", "A strategy passed the validation lab", bool(ok),
                    names or "None is approved yet. Validate one under Strategies; most fail, and that is the point.")]  # fmt: skip
        out.append(self._paper(ok, now))
        demo = self._broker_note("demo_test")
        out.append(Item("demo_test", "The connection test passed on this broker's demo account", demo is not None,
                        _when(demo) or f"Connect {self._demo}, then press Test this broker."))  # fmt: skip
        s = self.engine.risk.ledger.state.settings
        lim = self.proof.get("limits")
        good = isinstance(lim, dict) and lim.get("value") == settings_mark(s)
        text = (f"{s.risk_per_trade:.2%} per trade, trading stops for the day at -{s.daily_loss_lock:.1%}, "
                f"at most {s.max_open_positions} open trades.")  # fmt: skip
        if lim is not None and not good:
            text = "Your limits changed since you reviewed them. " + text
        out.append(Item("limits", "You reviewed your risk limits and the daily stop was tested", good, text))
        kill = self._broker_note("kill_switch")
        out.append(Item("kill_switch", "The kill switch closed trades on this broker's demo account", kill is not None,
                        _when(kill) or f"On {self._demo}, open a small trade, then press the kill switch."))  # fmt: skip
        phone = self.phone()
        out.append(Item("phone", "Alerts reach your phone", phone,
                        "Confirmed with a code." if phone else "Set up phone alerts, then type the code you receive."))  # fmt: skip
        return out

    def _paper(self, approved: list[Any], now: datetime) -> Item:
        name = f"{PAPER_DAYS_FOR_AUTO} days of practice with results inside the expected range"
        started = self.engine.permissions.state.paper_started
        if started is None:
            return Item("paper", name, False, "Practice trading has not started yet.")
        days = (now - started).days
        journal = self.engine.journal
        best = ""
        good = False
        for a in approved:
            trades = live_trades(journal, a, venue="paper") if journal is not None else []
            why = breach(a, trades)
            if why is None and len(trades) >= MIN_PAPER_TRADES:
                good, best = True, f"{a.strategy}: {len(trades)} practice trades inside the range."
                break
            best = why or f"{a.strategy}: {len(trades)} of {MIN_PAPER_TRADES} practice trades so far."
        done = good and now - started >= timedelta(days=PAPER_DAYS_FOR_AUTO)
        return Item("paper", name, done, f"{min(days, PAPER_DAYS_FOR_AUTO)} of {PAPER_DAYS_FOR_AUTO} days. "
                    + (best or "Needs an approved strategy that trades in the practice account."))  # fmt: skip

    def missing(self) -> list[str]:
        return [i.name for i in self.items() if not i.done]

    def view(self) -> dict[str, Any]:
        items = self.items()
        live = self.engine.live
        return {"items": [i.view() for i in items], "ready": all(i.done for i in items),
                "real_money": bool(getattr(live, "is_real", False)), "demo": bool(getattr(live, "is_demo", False)),
                "broker": self.broker if live is not None else None,
                "afterwards": [f"The first {START_SMALL_TRADES} trades with real money risk at most {START_SMALL_RISK:.2%} "
                               "each. Raising a limit always takes 24 hours.",
                               "A strategy whose results leave the tested range goes back to practice by itself.",
                               "A weekly review is waiting for you every Saturday."],
                "shadow": self.engine.shadow.report() if self.engine.shadow is not None else None}  # fmt: skip


def _when(hit: dict[str, Any] | None) -> str:
    return f"Done on {str(hit['at'])[:10]}." if hit else ""


def attach(engine: ExecutionEngine, checklist: GoLive) -> None:
    engine.permissions.missing = checklist.missing
    engine.permissions.real_money = lambda: bool(getattr(engine.live, "is_real", False))
    engine.permissions.confirm_again = lambda: engine.risk.ledger.raise_unconfirmed(engine.clock())
