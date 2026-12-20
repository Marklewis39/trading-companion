"""Read a trader's history from files the trader shared (T18): MT4 and MT5 HTML statements, Myfxbook and other
closed-trade CSV exports. Nothing here opens a website: no scraping, by design. Names and account numbers inside
the files are never kept."""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections.abc import Callable
from datetime import UTC, datetime
from html.parser import HTMLParser

from app.copytrade.models import CashFlow, ImportProblem, TraderHistory, TraderTrade, check

MAX_FILE = 20_000_000
_VOID = {"td", "th", "tr"}


def load(data: bytes, start_balance: float | None = None) -> TraderHistory:
    """Recognise the file by its content, not its name."""
    if not data.strip():
        raise ImportProblem("The file is empty")
    if len(data) > MAX_FILE:
        raise ImportProblem("The file is too large (20 MB at most)")
    if data[:4] == b"PK\x03\x04":
        raise ImportProblem(
            "This is an Excel file. Save the report as HTML (or export a CSV) and import that."
        )
    if data[:5] == b"%PDF-":
        raise ImportProblem(
            "PDF files cannot be read. Save the report as HTML (or export a CSV) and import that."
        )
    text = decode(data)
    if re.search(r"<\s*(html|table|tr)\b", text[:20_000], re.I):
        rows = _rows(text)
        return check(_mt5(rows) if _is_mt5(rows) else _mt4(rows, text), start_balance)
    return check(_csv(text), start_balance)


def decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):  # MT5 writes UTF-16
        return data.decode("utf-16", errors="replace")
    if data[1:2] == b"\x00":
        return data.decode("utf-16-le", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def num(s: str) -> float | None:
    """'10 000.50', '10,000.50', '1.234,56', '-5' → number; '' or text → None."""
    t = re.sub(r"[\s\u00a0\u202f']", "", s).replace("\u2212", "-")
    if "," in t and "." in t:
        t = t.replace(",", "") if t.rfind(".") > t.rfind(",") else t.replace(".", "").replace(",", ".")
    elif "," in t:
        t = t.replace(",", "") if re.fullmatch(r"[-+]?\d{1,3}(,\d{3})+", t) else t.replace(",", ".")
    return float(t) if re.fullmatch(r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?", t) else None


class _Table(HTMLParser):
    """Rows of cell texts; hidden cells (MT5 pads rows with them) are skipped."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._cell: list[str] | None = None
        self._hidden = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in _VOID:
            return
        self._end_cell()
        if tag == "tr":
            self.rows.append([])
            return
        self._hidden = "hidden" in (dict(attrs).get("class") or "").split()
        self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID or tag == "table":
            self._end_cell()

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def _end_cell(self) -> None:
        if self._cell is not None and not self._hidden:
            if not self.rows:
                self.rows.append([])
            self.rows[-1].append(" ".join("".join(self._cell).split()))
        self._cell = None


def _rows(text: str) -> list[list[str]]:
    p = _Table()
    p.feed(text)
    p.close()
    return [r for r in p.rows if any(r)]


_MT_TIME = re.compile(r"\d{4}\.\d{2}\.\d{2} \d{2}:\d{2}(:\d{2})?$")


def _mt_time(s: str) -> datetime | None:
    if not _MT_TIME.match(s):
        return None
    return datetime.strptime(s, "%Y.%m.%d %H:%M:%S" if s.count(":") == 2 else "%Y.%m.%d %H:%M").replace(
        tzinfo=UTC
    )


def _price(s: str) -> float | None:
    v = num(s)
    return v if v else None  # 0 means "not set"


def _currency(rows: list[list[str]]) -> str:
    head = " ".join(" ".join(r) for r in rows[:12])
    m = re.search(r"Currency:\s*([A-Z]{3,4})\b", head) or re.search(
        r"Account:\s*\S+\s*\(([A-Z]{3,4})\b", head
    )
    return m.group(1) if m else ""


NO_OPEN = (
    "This file lists closed trades only. Trades still open, which may be losing, are not in it: ask for them."
)
SERVER_TIME = "Times are the broker's server time, so they can be a few hours off."


# ---------------------------------------------------------------- MT4


def _mt4(rows: list[list[str]], text: str) -> TraderHistory:
    """Ticket | Open time | Type | Size | Item | Price | S/L | T/P | Close time | Price | Commission | Taxes | Swap
    | Profit. Balance rows have the amount last; cancelled orders have no profit; open trades have no close time."""
    if not any("Ticket" in r and "Item" in r for r in rows):
        raise ImportProblem("This web page is not an MT4 or MT5 report. In MetaTrader, open the history, right-click, "
                            "and choose to save the report (detailed report in MT4, HTML in MT5).")  # fmt: skip
    trades, flows = [], []
    for r in rows:
        if len(r) < 4 or not r[0].isdigit():
            continue
        opened, kind = _mt_time(r[1]), r[2].lower()
        if opened is None:
            continue
        if kind in ("balance", "credit"):
            amount = num(r[-1])
            if amount:
                flows.append(CashFlow(time=opened, amount=amount))
            continue
        if kind not in ("buy", "sell") or len(r) < 14:
            continue
        size, o, c, profit = num(r[3]), _price(r[5]), _price(r[9]), num(r[13])
        if not size or o is None or c is None or profit is None:
            continue
        trades.append(TraderTrade(id=r[0], symbol=r[4].upper(), side=1 if kind == "buy" else -1, lots=size, opened=opened,
                                  closed=_mt_time(r[8]), open_price=o, close_price=c, profit=profit, stop=_price(r[6]),
                                  commission=(num(r[10]) or 0.0) + (num(r[11]) or 0.0), swap=num(r[12]) or 0.0))  # fmt: skip
    # "[sl]" in the ticket's tooltip says the stop-loss closed the trade
    hit = set(re.findall(r"title=[\"'][^\"']*\[sl\][^\"']*[\"'][^>]*>\s*(\d+)", text, re.I))
    trades = [t.model_copy(update={"stopped_out": True}) if t.id in hit else t for t in trades]
    return TraderHistory(
        source="mt4_statement", currency=_currency(rows), trades=trades, flows=flows, notes=[SERVER_TIME]
    )


# ---------------------------------------------------------------- MT5


def _is_mt5(rows: list[list[str]]) -> bool:
    return any("Position" in r and "Symbol" in r for r in rows) or any(
        "Deal" in r and "Direction" in r for r in rows
    )


def _mt5(rows: list[list[str]]) -> TraderHistory:
    trades: list[TraderTrade] = []
    flows: list[CashFlow] = []
    start, section, deal_cols, held = None, "", [], 0.0
    for r in rows:
        if len(r) == 1:
            section = r[0].strip().lower()
            continue
        if "Position" in r and "Symbol" in r:
            section = section if section == "open positions" else "positions"
            continue
        if "Deal" in r and "Direction" in r:
            section, deal_cols = "deals", r
            continue
        if "Order" in r and "Symbol" in r and "Deal" not in r:
            section = "orders"
            continue
        at = _mt_time(r[0])
        if at is None:
            continue
        if section == "positions" and len(r) >= 13 and r[3].lower() in ("buy", "sell"):
            closed, size, o, c, profit = _mt_time(r[8]), num(r[4]), _price(r[5]), _price(r[9]), num(r[12])
            if closed is None or not size or o is None or c is None or profit is None:
                continue
            trades.append(TraderTrade(id=r[1], symbol=r[2].upper(), side=1 if r[3].lower() == "buy" else -1, lots=size,
                                      opened=at, closed=closed, open_price=o, close_price=c, profit=profit, stop=_price(r[6]),
                                      commission=num(r[10]) or 0.0, swap=num(r[11]) or 0.0))  # fmt: skip
        elif section == "open positions" and len(r) >= 11 and r[3].lower() in ("buy", "sell"):
            # Time | Position | Symbol | Type | Volume | Price | S/L | T/P | Market price | Swap | Profit
            size, o, c, profit = num(r[4]), _price(r[5]), _price(r[8]), num(r[10])
            if size and o is not None and c is not None and profit is not None:
                trades.append(TraderTrade(id=r[1], symbol=r[2].upper(), side=1 if r[3].lower() == "buy" else -1, lots=size,
                                          opened=at, closed=None, open_price=o, close_price=c, profit=profit,
                                          stop=_price(r[6]), swap=num(r[9]) or 0.0))  # fmt: skip
        elif section == "deals" and len(r) == len(deal_cols):
            d = dict(zip(deal_cols, r, strict=True))
            size = num(d.get("Volume", "")) or 0.0
            held += {"in": size, "out": -size}.get(d.get("Direction", "").lower(), 0.0)
            profit, balance = num(d.get("Profit", "")) or 0.0, num(d.get("Balance", ""))
            if (
                start is None and balance is not None
            ):  # a report of part of the history starts with money in it
                fees = sum(num(d.get(k, "")) or 0.0 for k in ("Commission", "Fee", "Swap"))
                start = round(balance - profit - fees, 2)
            if d.get("Type", "").lower() in ("balance", "credit", "bonus") and profit:
                flows.append(CashFlow(time=at, amount=profit))
    # more opened than closed, and no list of open positions: something is still running and not shown
    complete = bool(deal_cols) and (abs(held) < 1e-6 or any(t.closed is None for t in trades))
    return TraderHistory(source="mt5_report", open_known=complete, currency=_currency(rows), trades=trades, flows=flows,
                         start_balance=max(start or 0.0, 0.0), notes=[SERVER_TIME] + ([] if complete else [NO_OPEN]))  # fmt: skip


# ---------------------------------------------------------------- CSV

_COLS: dict[str, tuple[str, ...]] = {
    "id": ("ticket", "position", "positionid", "tradeid", "id", "orderid"),
    "opened": ("opendate", "opentime", "entrytime", "openedat", "createtime", "opened"),
    "closed": ("closedate", "closetime", "exittime", "closedat", "closed"),
    "symbol": ("symbol", "item", "market", "instrument", "contracts", "pair", "asset"),
    "side": ("action", "type", "side", "direction"),
    "lots": ("lots", "unitslots", "size", "volume", "qty", "quantity", "units", "amount"),
    "stop": ("sl", "stoploss", "stop"),
    "open_price": ("openprice", "entryprice", "openrate", "avgentryprice"),
    "close_price": ("closeprice", "exitprice", "closerate", "avgexitprice"),
    "commission": ("commission", "fee", "fees", "tradingfee"),
    "swap": ("swap", "rollover", "funding", "interest"),
    "profit": ("profit", "pnl", "closedpnl", "netprofit", "realizedpnl", "pl"),
}
_SIDES = {"buy": 1, "long": 1, "sell": -1, "short": -1}
_FLOWS = {"deposit": 1, "withdrawal": -1, "withdraw": -1, "balance": 0, "credit": 0}


def _csv(text: str) -> TraderHistory:
    lines = text.strip().splitlines()
    head = next((i for i, ln in enumerate(lines[:30]) if _columns(_split(ln))), None)
    if head is None:
        raise ImportProblem(
            "The columns were not recognised. The file needs one row per closed trade with: open time, close time, "
            "symbol, buy or sell, lots, open price, close price and profit (a Myfxbook export has them all). "
            "Lists of single orders or fills do not work."
        )
    delim = _delim(lines[head])
    cols = _columns(_split(lines[head]))
    raw = list(csv.reader(io.StringIO("\n".join(lines[head + 1 :])), delimiter=delim))

    def get(r: list[str], k: str) -> str:
        return r[cols[k]].strip() if k in cols and cols[k] < len(r) else ""

    to_time, note = _dates([get(r, k) for r in raw for k in ("opened", "closed")])
    trades, flows, skipped = [], [], 0
    for i, r in enumerate(raw):
        kind, at, profit = get(r, "side").lower(), to_time(get(r, "opened")), num(get(r, "profit"))
        if kind in _FLOWS:
            if at is not None and profit:
                flows.append(CashFlow(time=at, amount=abs(profit) * _FLOWS[kind] if _FLOWS[kind] else profit))
            continue
        size, o, c = num(get(r, "lots")), _price(get(r, "open_price")), _price(get(r, "close_price"))
        closed = to_time(get(r, "closed"))
        if (
            kind not in _SIDES
            or not size
            or o is None
            or c is None
            or profit is None
            or at is None
            or closed is None
        ):
            skipped += any(x.strip() for x in r)
            continue
        trades.append(TraderTrade(id=get(r, "id") or str(i + 1), symbol=get(r, "symbol").upper(), side=_SIDES[kind],
                                  lots=abs(size), opened=at, closed=max(closed, at), open_price=o, close_price=c,
                                  profit=profit, commission=num(get(r, "commission")) or 0.0,
                                  swap=num(get(r, "swap")) or 0.0, stop=_price(get(r, "stop"))))  # fmt: skip
    notes = [NO_OPEN] + ([note] if note else [])
    if skipped:
        notes.append(f"{skipped} row(s) were not closed trades and were left out.")
    if not flows:
        notes.append("The file lists no deposits or withdrawals, so returns may be wrong if there were any.")
    return TraderHistory(
        source="csv", trades=trades, flows=flows, stops_known="stop" in cols, open_known=False, notes=notes
    )


def _delim(line: str) -> str:
    return max(",;\t", key=line.count)


def _split(line: str) -> list[str]:
    return next(csv.reader([line], delimiter=_delim(line)), [])


def _columns(names: list[str]) -> dict[str, int]:
    """Our field → column number; empty unless every field a closed trade needs is there."""
    norm = [re.sub(r"[^a-z]", "", n.lower()) for n in names]
    found = {}
    for key, options in _COLS.items():
        at = next((norm.index(o) for o in options if o in norm), None)
        if at is not None:
            found[key] = at
    need = {"opened", "closed", "symbol", "side", "lots", "open_price", "close_price", "profit"}
    return found if need <= found.keys() else {}


def _dates(values: list[str]) -> tuple[Callable[[str], datetime | None], str]:
    """One format for the whole file. 03/04/2024 is ambiguous: other rows decide (a number above 12 is a day)."""
    pairs = [m.groups() for v in values if (m := re.match(r"(\d{1,2})[/.\-](\d{1,2})[/.\-]\d{4}", v))]
    day_first = any(int(a) > 12 for a, _ in pairs)
    month_first = any(int(b) > 12 for _, b in pairs)
    if day_first and month_first:
        raise ImportProblem("The dates in this file mix day/month and month/day, so they cannot be trusted")
    note = ("The dates could be read as month/day or day/month; month/day was used, as Myfxbook writes them."
            if pairs and not day_first and not month_first else "")  # fmt: skip

    def parse(v: str) -> datetime | None:
        v = v.strip().replace("T", " ").removesuffix("Z").removesuffix(" UTC")
        m = re.match(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})(.*)", v)
        if m:
            a, b, y, rest = m.groups()
            d, mo = (a, b) if day_first else (b, a)
            v = f"{y}-{int(mo):02d}-{int(d):02d}{rest}"
        try:
            t = datetime.fromisoformat(re.sub(r"^(\d{4})[./](\d{2})[./](\d{2})", r"\1-\2-\3", v))
        except ValueError:
            return None
        return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)

    return parse, note


def fingerprint(h: TraderHistory) -> str:
    """Same trades → same id, so importing a file twice does not create a second trader."""
    body = "|".join(f"{t.opened.isoformat()}{t.symbol}{t.side}{t.lots}{t.open_price}" for t in sorted(h.trades, key=lambda t: (t.opened, t.id)))  # fmt: skip
    return hashlib.sha256(body.encode()).hexdigest()[:12]
