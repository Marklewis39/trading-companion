"""A trader's track record, whatever it was imported from (T18). Plain floats: this is analysis, never an order."""

from __future__ import annotations

from pydantic import AwareDatetime, Field

from app.domain.base import DomainModel


class ImportProblem(ValueError):
    """The file cannot be used; the message says why in plain language."""


class TraderTrade(DomainModel):
    """One position from open to close. ``closed`` is None while it is still open: ``close_price`` is then the
    last known price and ``profit`` the floating result."""

    id: str
    symbol: str
    side: int = Field(description="+1 buy, -1 sell")
    lots: float = Field(gt=0)
    opened: AwareDatetime
    closed: AwareDatetime | None
    open_price: float = Field(gt=0)
    close_price: float = Field(gt=0)
    profit: float  # price result, account money
    commission: float = 0.0
    swap: float = 0.0
    stop: float | None = None  # None: no stop-loss on record
    stopped_out: bool = False  # the broker says a stop-loss closed it

    @property
    def net(self) -> float:
        return self.profit + self.commission + self.swap


class CashFlow(DomainModel):
    """Money paid in (+) or out (-); never counted as trading performance."""

    time: AwareDatetime
    amount: float


class TraderHistory(DomainModel):
    source: str  # mt4_statement | mt5_report | csv | mt5_account
    currency: str = ""
    trades: list[TraderTrade]
    flows: list[CashFlow] = Field(default_factory=list)
    start_balance: float = 0.0  # before the first trade and the first flow
    stops_known: bool = True  # False: the source does not say whether trades had a stop-loss
    open_known: bool = True  # False: trades still open (perhaps losing) are missing from the source
    notes: list[str] = Field(default_factory=list)

    @property
    def closed(self) -> list[TraderTrade]:
        return sorted((t for t in self.trades if t.closed is not None), key=lambda t: (t.closed, t.id))

    @property
    def open(self) -> list[TraderTrade]:
        return [t for t in self.trades if t.closed is None]


def check(h: TraderHistory, start_balance: float | None = None) -> TraderHistory:
    """Shared end of every import: enough trades, and a known starting balance (percentages need one)."""
    if not h.closed:
        raise ImportProblem("No closed trades were found in this history")
    begins = min(t.opened for t in h.trades)
    funded = h.start_balance + sum(f.amount for f in h.flows if f.time <= begins)
    if start_balance is not None and funded <= 0:
        h = h.model_copy(update={"start_balance": start_balance})
        funded += start_balance
    if funded <= 0:
        raise ImportProblem(
            "This history does not say how much money the account started with. Type the starting balance and try again."
        )
    return h
