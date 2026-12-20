"""T18: imports, time-weighted returns, danger detectors, verdicts."""

from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest

from app.copytrade import importers
from app.copytrade.analysis import analyse
from app.copytrade.detectors import Context, run_all
from app.copytrade.equity import build
from app.copytrade.models import CashFlow, ImportProblem, TraderHistory, check
from app.copytrade.store import TraderStore, brief

from . import traders as t


@pytest.fixture(scope="module")
def market() -> t.Market:
    return t.Market()


def scores(h: TraderHistory, m: t.Market) -> dict[str, float]:
    return {f.key: f.score for f in run_all(h, build(h, m.bars()))}


# ---------------------------------------------------------------- detectors and verdicts


@pytest.mark.parametrize(
    ("make", "keys"),
    [
        (t.martingale, ["martingale"]),
        (t.grid, ["grid", "averaging_down", "no_stop", "hidden_drawdown"]),
        (t.never_takes_a_loss, ["no_stop", "hidden_drawdown", "win_rate_trap"]),
    ],
    ids=["martingale", "grid", "no stop"],
)
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_dangerous_traders_are_flagged_and_avoided(make, keys, seed: int) -> None:  # type: ignore[no-untyped-def]
    """Acceptance: synthetic martingale, grid and no-stop histories score above 0.8."""
    m = t.Market(seed=seed)
    h = make(m)
    got = scores(h, m)
    main = keys[0]
    assert got[main] > 0.8, got
    card = analyse(h, m.bars())
    assert card["verdict"] == "Avoid" and card["score"] < 40 and card["copy"]["share"] == 0
    flagged = {d["key"] for d in card["detectors"] if d["level"] == "red"}
    assert main in flagged and all(d["evidence"] for d in card["detectors"] if d["key"] == main)


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_a_long_steady_stop_using_history_passes(seed: int) -> None:
    m = t.Market(seed=seed)
    card = analyse(t.steady(m, seed=seed), m.bars())
    assert card["verdict"] == "Copy", (card["reasons"], card["gates"])
    assert card["score"] >= 70 and 0 < card["copy"]["share"] <= 0.2
    assert all(g["ok"] for g in card["gates"])


def test_lucky_coin_flippers_rarely_pass_and_not_when_the_list_is_counted() -> None:
    """No skill at all: about 1 in 20 looks skilled by luck (measured: 20 of 300). Saying how many traders were
    looked at before choosing removes most of those."""
    alone = listed = 0
    for seed in range(60):
        m = t.Market(seed=1000 + seed)
        h = t.steady(m, edge=0.5, seed=seed)
        alone += analyse(h, m.bars())["verdict"] == "Copy"
        listed += analyse(h, m.bars(), screened=60)["verdict"] == "Copy"
    assert alone <= 7 and listed <= 1


def test_a_short_record_is_watch_even_when_good() -> None:
    m = t.Market(months=5)
    card = analyse(t.steady(m, edge=0.75), m.bars())
    assert card["verdict"] == "Watch" and any("months of history" in r for r in card["reasons"])


def test_a_handful_of_trades_is_unproven_not_dangerous(market: t.Market) -> None:
    b = t.Book(market)
    for k in range(5):
        b.add(24 + 10 * k, 30 + 10 * k, 1, 0.01, stop=1.0)
        b.trades[-1] = b.trades[-1].model_copy(update={"profit": -1.0})
    card = analyse(b.history(), market.bars())
    assert card["verdict"] == "Watch" and card["score"] < 70
    assert any("Only a few weeks of history" in r for r in card["reasons"])


def test_without_prices_a_trader_cannot_be_copy(market: t.Market) -> None:
    card = analyse(t.steady(market))
    assert card["verdict"] == "Watch"
    assert {d["key"]: d["level"] for d in card["detectors"]}["hidden_drawdown"] == "unknown"
    assert any("No matching price history for EURUSD" in n for n in card["notes"])


def test_prices_from_another_market_are_not_used(market: t.Market) -> None:
    assert build(t.steady(market), t.Market(seed=99).bars()).priced == []


def test_candles_are_aligned_when_the_statement_uses_server_time(market: t.Market) -> None:
    h = t.steady(market)
    late = [x.model_copy(update={"opened": x.opened + timedelta(hours=2), "closed": x.closed + timedelta(hours=2)})
            for x in h.trades if x.closed]  # fmt: skip
    assert build(h.model_copy(update={"trades": late}), market.bars()).priced == ["EURUSD"]


def test_choosing_the_best_of_many_lowers_the_odds_of_skill() -> None:
    m = t.Market(months=13, seed=2)
    h = t.steady(m, edge=0.55, seed=2)
    alone, best = (analyse(h, m.bars(), screened=n)["metrics"]["dsr"] for n in (1, 500))
    assert best < alone


def test_unstated_stops_are_unknown_not_safe(market: t.Market) -> None:
    h = t.steady(market).model_copy(update={"stops_known": False})
    f = next(x for x in run_all(h, build(h)) if x.key == "no_stop")
    assert not f.measured and f.level == "unknown"


# ---------------------------------------------------------------- returns


def test_deposits_and_withdrawals_do_not_change_returns() -> None:
    """Acceptance: TWR. +10%, a deposit that triples the money, then -5%: the return is 1.10 x 0.95 - 1."""
    m = t.Market(months=2)
    b = t.Book(m, 10_000)
    for i, j in ((24, 48), (200, 220)):
        b.add(i, j, 1, 1.0)
    b.trades[0] = b.trades[0].model_copy(update={"profit": 1_000.0})
    b.trades[1] = b.trades[1].model_copy(update={"profit": -1_650.0})
    plain = build(b.history())
    b.flows.append(CashFlow(time=m.t[100], amount=22_000))
    cv = build(b.history())
    assert cv.index[-1] == pytest.approx(1.10 * 0.95)
    assert cv.balance[-1] == pytest.approx(10_000 + 22_000 + 1_000 - 1_650)
    assert plain.index[-1] == pytest.approx(1.10 * (1 - 1_650 / 11_000))
    b.flows.append(CashFlow(time=m.t[300], amount=-30_000))
    assert build(b.history()).index[-1] == pytest.approx(1.10 * 0.95)


def test_a_deposit_while_a_trade_is_open_is_not_profit() -> None:
    m = t.Market(months=2)
    b = t.Book(m, 10_000)
    tr = b.add(24, 200, 1, 0.1)
    b.flows.append(CashFlow(time=m.t[100], amount=90_000))
    cv = build(b.history(), m.bars())
    before, after = (float(m.o[100] - m.o[24]) * 10_000, float(m.o[200] - m.o[100]) * 10_000)
    assert before + after == pytest.approx(tr.profit, abs=0.02)
    assert cv.index[-1] == pytest.approx((1 + before / 10_000) * (1 + after / (100_000 + before)), abs=1e-5)


def test_an_emptied_and_refilled_account_is_called_out(market: t.Market) -> None:
    b = t.Book(market, 1_000)
    for k in range(20):
        b.add(24 + 10 * k, 30 + 10 * k, 1, 0.1)
        b.trades[-1] = b.trades[-1].model_copy(update={"profit": -49.0})
    b.flows.append(CashFlow(time=market.t[300], amount=5_000))
    b.add(310, 320, 1, 0.1)
    f = next(x for x in run_all(b.history(), build(b.history())) if x.key == "manipulation")
    assert f.score == 1.0 and "refilled 1 time" in f.text


def test_peers_are_trades_open_at_the_same_time(market: t.Market) -> None:
    b = t.Book(market)
    b.add(24, 50, 1, 0.1), b.add(30, 60, 1, 0.1), b.add(40, 45, -1, 0.1), b.add(55, 70, 1, 0.1)
    c = Context(b.history(), build(b.history()))
    assert {k: [p.id for p in v] for k, v in c.peers.items()} == {"1": [], "2": ["1"], "3": [], "4": ["2"]}


# ---------------------------------------------------------------- imports


def row(*cells: str) -> str:
    return "<tr>" + "".join(c if c.startswith("<td") else f"<td>{c}</td>" for c in cells) + "</tr>"


MT4 = "<html><body><table>" + "".join([
    row("<td colspan=2><b>Account: 5550001</b></td>", "<td><b>Name: Jane Roe</b></td>", "<td><b>Currency: USD</b></td>"),
    row("Closed Transactions:"),
    row("Ticket", "Open Time", "Type", "Size", "Item", "Price", "S / L", "T / P", "Close Time", "Price", "Commission",
        "Taxes", "Swap", "Profit"),
    row("1", "2024.01.02 08:00", "balance", "<td colspan=10>Deposit</td>", "10 000.00"),
    row('<td title="[sl]">2</td>', "2024.01.03 10:00:05", "buy", "0.10", "eurusd.m", "1.10000", "1.09500", "1.11000",
        "2024.01.03 15:00:00", "1.09500", "-0.70", "0.00", "-0.10", "-50.00"),
    row("3", "2024.01.04 10:00", "sell", "1.00", "xauusd", "2050.00", "0.00", "0.00", "2024.01.05 15:00", "2040.00",
        "0.00", "0.00", "0.00", "1 000.00"),
    row("4", "2024.01.04 11:00", "buy limit", "1.00", "xauusd", "2000.00", "0.00", "0.00", "2024.01.05 15:00", "2040.00",
        "<td colspan=4>cancelled</td>"),
    row("Open Trades:"),
    row("5", "2024.01.08 10:00", "buy", "0.10", "eurusd.m", "1.10000", "0.00000", "0.00000", "", "1.09000", "0.00",
        "0.00", "0.00", "-100.00"),
]) + "</table></body></html>"  # fmt: skip


def test_mt4_statement() -> None:
    h = importers.load(MT4.encode("cp1252"))
    assert (h.source, h.currency, len(h.closed), len(h.open)) == ("mt4_statement", "USD", 2, 1)
    a, b = h.closed
    assert (a.symbol, a.side, a.lots, a.stop, a.stopped_out, a.net) == (
        "EURUSD.M",
        1,
        0.1,
        1.095,
        True,
        pytest.approx(-50.8),
    )
    assert (b.side, b.profit, b.stop) == (-1, 1000.0, None)
    assert [f.amount for f in h.flows] == [10_000.0]
    assert "Jane" not in h.model_dump_json() and "5550001" not in h.model_dump_json()
    assert build(h).equity[-1] == pytest.approx(10_000 - 50.8 + 1000 - 100)


HIDE = '<td class="hidden" colspan="8"></td>'
MT5 = "<html><body><table>" + "".join([
    row("<th>Name:</th>", "<td>Jane Roe</td>"), row("<th>Account:</th>", "<td>5550001 (EUR, Broker-Demo, demo, Hedge)</td>"),
    row("<th>Positions</th>"),
    row("Time", "Position", "Symbol", "Type", "Volume", "Price", "S / L", "T / P", "Time", "Price", "Commission", "Swap", "Profit"),
    row("2024.01.03 10:00:05", "77", "EURUSD", "buy", HIDE, "0.10", "1.10000", "1.09500", "", "2024.01.03 15:00:00",
        "1.10500", "-0.70", "0.00", "50.00"),
    row("<th>Orders</th>"),
    row("Open Time", "Order", "Symbol", "Type", "Volume", "Price", "S / L", "T / P", "Time", "State", "Comment"),
    row("2024.01.03 10:00:05", "77", "EURUSD", "buy", "0.10 / 0.10", "market", "1.09500", "", "2024.01.03 10:00:05", "filled", ""),
    row("<th>Deals</th>"),
    row("Time", "Deal", "Symbol", "Type", "Direction", "Volume", "Price", "Order", "Commission", "Fee", "Swap", "Profit",
        "Balance", "Comment"),
    row("2024.01.03 10:00:05", "9", "EURUSD", "buy", "in", "0.10", "1.10000", "77", "-0.35", "0.00", "0.00", "0.00", "2 499.65", ""),
    row("2024.01.03 15:00:00", "10", "EURUSD", "sell", "out", "0.10", "1.10500", "78", "-0.35", "0.00", "0.00", "50.00", "2 549.30", ""),
    row("2024.01.04 09:00:00", "11", "", "balance", "", "", "", "", "0.00", "0.00", "0.00", "-500.00", "2 049.30", "out"),
]) + "</table></body></html>"  # fmt: skip


def test_mt5_report_in_utf16_with_hidden_cells_and_a_partial_period() -> None:
    h = importers.load(MT5.encode("utf-16"))
    assert (h.source, h.currency, h.start_balance) == ("mt5_report", "EUR", 2500.0)
    (a,) = h.closed
    assert (a.lots, a.open_price, a.stop, a.net) == (0.1, 1.1, 1.095, pytest.approx(49.3))
    assert [f.amount for f in h.flows] == [-500.0]
    assert build(h).balance[-1] == pytest.approx(2049.30)
    assert "Jane" not in h.model_dump_json()


MYFX = """Tags,Ticket,Open Date,Close Date,Symbol,Action,Units/Lots,SL,TP,Open Price,Close Price,Commission,Swap,Pips,Profit,Gain
,1,01/02/2024 08:00,,,Deposit,,,,,,,,,"10,000.00",
,2,01/13/2024 10:00,01/14/2024 11:00,EURUSD,Buy,0.10,1.09000,0,1.10000,1.10500,-0.70,0,50,50.00,0.5
,3,02/05/2024 10:00,02/05/2024 12:00,EURUSD,Sell,0.10,0,0,1.10000,1.10500,0,0,-50,-50.00,-0.5
,4,02/06/2024 10:00,,EURUSD,Buy Limit,0.10,0,0,1.10000,,,,,,
,5,03/01/2024 08:00,,,Withdrawal,,,,,,,,,-200.00,
"""


def test_myfxbook_csv() -> None:
    h = importers.load(MYFX.encode())
    assert [x.opened.strftime("%Y-%m-%d") for x in h.closed] == ["2024-01-13", "2024-02-05"]
    assert [f.amount for f in h.flows] == [10_000.0, -200.0] and [x.stop for x in h.closed] == [1.09, None]
    assert any("1 row(s)" in n for n in h.notes) and any("closed trades only" in n for n in h.notes)


def test_a_closed_trades_file_cannot_hide_open_losers(market: t.Market) -> None:
    """The grid trader's open losers are missing from a CSV export: unknown, never "clear", so never Copy."""
    h = t.steady(market).model_copy(update={"open_known": False})
    card = analyse(h, market.bars())
    assert card["verdict"] == "Watch" and any("still open" in r for r in card["reasons"])
    assert not importers.load(MYFX.encode()).open_known
    part = MT5.replace("<td>out</td>", "<td>in</td>", 1)
    assert (
        importers.load(MT5.encode("utf-16")).open_known
        and not importers.load(part.encode("utf-16")).open_known
    )


def test_other_csv_dialects_and_missing_balance() -> None:
    text = "Open time;Close time;Symbol;Side;Qty;Entry price;Exit price;PnL\n2024-01-13 10:00;2024-01-14T11:00:00Z;BTCUSDT;Long;0,5;40000;41000;500\n"
    with pytest.raises(ImportProblem, match="starting balance"):
        importers.load(text.encode())
    h = importers.load(text.encode(), 2_000)
    assert h.start_balance == 2_000 and h.closed[0].lots == 0.5 and not h.stops_known


@pytest.mark.parametrize(
    ("data", "says"),
    [
        (b"  ", "empty"),
        (b"PK\x03\x04xx", "Excel"),
        (b"%PDF-1.4", "PDF"),
        (b"<html><table><tr><td>hi</td></tr></table></html>", "not an MT4 or MT5 report"),
        (b"Time,Price,Qty\n1,2,3\n", "columns were not recognised"),
        (MYFX.replace("01/13/2024 10", "13/01/2024 10").encode(), "mix day/month"),
        ("\n".join(MYFX.splitlines()[:2]).encode(), "No closed trades"),
    ],
)
def test_unusable_files_say_why(data: bytes, says: str) -> None:
    with pytest.raises(ImportProblem, match=says):
        importers.load(data)


def test_numbers() -> None:
    got = [
        importers.num(x)
        for x in ("10 000.50", "10,000.50", "1.234,56", "0,5", "1,000", "\u22125", "", "abc", "1.2.3")
    ]
    assert got == [10000.5, 10000.5, 1234.56, 0.5, 1000.0, -5.0, None, None, None]


def test_no_network_code_in_the_package() -> None:
    """Acceptance: nothing here can scrape a website."""
    banned = {"httpx", "requests", "urllib", "aiohttp", "socket", "http", "websockets", "ccxt"}
    for f in Path(importers.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            assert not {n.split(".")[0] for n in names} & banned, f.name


def test_store_round_trip(tmp_path: Path, market: t.Market) -> None:
    h = check(t.steady(market))
    s = TraderStore(tmp_path / "copy")
    doc = s.save("Steady", h, analyse(h, market.bars()))
    assert s.save("Again", h, analyse(h))["id"] == doc["id"] and len(s.cards()) == 1
    assert brief(s.cards()[0])["verdict"] == "Watch" and s.history(doc["id"]) == h
    assert s.card("../secrets") is None and not s.remove("..") and s.remove(doc["id"]) and s.cards() == []
    assert np.isfinite(doc["score"])
