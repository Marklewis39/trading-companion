"""Backtest reports (T13): a JSON document and a self-contained HTML page in plain language.

The verdict is the first thing on the page and never hides costs, e.g. "Profitable before costs, not after costs".
"""

from __future__ import annotations

import html
import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from app.lab.backtest.engine import BacktestResult
from app.lab.metrics import compute

MIN_TRADES = 30


def verdict(m: dict[str, Any], bench: dict[str, Any] | None) -> tuple[str, str]:
    """(level, sentence). Levels: good, mixed, bad."""
    n = m.get("trades", 0)
    gross, net = m.get("gross_pnl", 0.0) or 0.0, m.get("net_pnl", 0.0) or 0.0
    rnd = (bench or {}).get("random") or {}
    beaten = rnd.get("beaten_share")
    if n == 0:
        return "bad", "No trades: the strategy found no setups in this period."
    if gross <= 0:
        text, level = "Lost money even before costs.", "bad"
    elif net <= 0:
        text, level = "Profitable before costs, not after costs.", "bad"
    elif beaten is not None and beaten < 0.95:
        text = (f"Made money after costs, but random entries with the same exits did as well in "
                f"{round((1 - beaten) * 100)} of 100 runs: no evidence of an edge yet.")  # fmt: skip
        level = "mixed"
    else:
        text, level = (
            "Profitable after costs" + (", and better than 95 of 100 random-entry runs." if beaten else "."),
            "good",
        )
    if n < MIN_TRADES:
        text += f" Only {n} trades: too few to judge."
        level = "mixed" if level == "good" else level
    return level, text


def build(
    result: BacktestResult, bench: dict[str, Any] | None = None, replay: str | None = None
) -> dict[str, Any]:
    cfg = result.config
    m = compute(result.equity, result.trades, float(cfg.start_balance))
    level, text = verdict(m, bench)
    notes = ["Past results do not promise future results. Paper-trade before risking money."]
    if any(s.endswith("stock") for s in result.symbols) or any(
        x.get("asset_classes") == ["stock"] for x in result.strategies
    ):
        notes.append(
            "Stocks: only today's listed companies are in the data (survivorship bias flatters results)."
        )
    if result.halts:
        notes.append(f"Your drawdown limit paused trading {len(result.halts)} time(s); live, you would review "
                     "before continuing. Here trading resumed the next day.")  # fmt: skip
    costs_split = {
        "spread": sum(t.spread_cost for t in result.trades), "slippage": sum(t.slippage_cost for t in result.trades),
        "commission": -sum(t.commission for t in result.trades), "swap_and_funding": -sum(t.swap for t in result.trades),
    }  # fmt: skip
    return {
        "verdict": {"level": level, "text": text},
        "strategies": result.strategies, "symbols": result.symbols, "timeframe": cfg.timeframe.value,
        "start": result.start.isoformat(), "end": result.end.isoformat(), "fingerprint": result.fingerprint,
        "config": cfg.describe(), "metrics": m, "costs": costs_split, "benchmarks": bench or {},
        "rejections": dict(result.rejections.most_common()), "halts": [(t.isoformat(), r) for t, r in result.halts],
        "signals": result.signals, "replay": replay, "notes": notes,
        "trades": [t.to_dict() for t in result.trades],
        "equity": {"time": [t.isoformat() for t in result.equity["time"]],
                   "equity": result.equity["equity"].round(2).tolist()},
    }  # fmt: skip


def summary(doc: dict[str, Any]) -> dict[str, Any]:
    """The small part of a report the panel shows (no trade list or equity curve)."""
    m = doc["metrics"]
    keys = ("total_return", "cagr", "max_drawdown", "win_rate", "trades", "expectancy_r", "profit_factor", "sharpe",
            "cost_share", "gross_pnl", "net_pnl", "longest_losing_streak")  # fmt: skip
    return {"id": doc["fingerprint"], "verdict": doc["verdict"], "strategies": [s["id"] for s in doc["strategies"]],
            "names": [s["name"] for s in doc["strategies"]], "symbols": doc["symbols"], "timeframe": doc["timeframe"],
            "start": doc["start"], "end": doc["end"], "metrics": {k: m.get(k) for k in keys},
            "benchmarks": doc.get("benchmarks", {}), "costs": doc.get("costs", {}),
            "rejections": doc.get("rejections", {}), "replay": doc.get("replay"), "notes": doc.get("notes", [])}  # fmt: skip


# ---------------------------------------------------------------- HTML

_CSS = """
body{font:14px/1.5 system-ui,Segoe UI,sans-serif;margin:24px auto;max-width:960px;color:#1d2433;padding:0 16px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px}.muted{color:#667085}
.verdict{padding:12px 16px;border-radius:10px;font-size:16px;font-weight:600;margin:16px 0}
.good{background:#e7f6ec;color:#0f6b34}.mixed{background:#fff6e0;color:#8a5a00}.bad{background:#fdecec;color:#a11d1d}
table{border-collapse:collapse;width:100%}td,th{padding:4px 8px;border-bottom:1px solid #eaecf0;text-align:right}
td:first-child,th:first-child{text-align:left}.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.tile{border:1px solid #eaecf0;border-radius:10px;padding:8px 10px}.tile b{display:block;font-size:18px}
.hm td{text-align:center;font-size:12px;padding:3px}svg{width:100%;height:auto}
"""


def _pct(x: float | None, digits: int = 1) -> str:
    return "–" if x is None or not math.isfinite(x) else f"{x * 100:+.{digits}f}%"


def _num(x: float | None, digits: int = 2) -> str:
    return "–" if x is None or not math.isfinite(x) else f"{x:,.{digits}f}"


def _line_svg(
    values: list[float], w: int = 900, h: int = 220, colour: str = "#2f6fdb", fill: bool = False
) -> str:
    if len(values) < 2:
        return ""
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    pts = [(i * w / (len(values) - 1), h - 8 - (v - lo) / span * (h - 16)) for i, v in enumerate(values)]
    path = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    area = f'<polygon points="0,{h} {path} {w},{h}" fill="{colour}" opacity="0.15"/>' if fill else ""
    return (f'<svg viewBox="0 0 {w} {h}" role="img">{area}<polyline points="{path}" fill="none" '
            f'stroke="{colour}" stroke-width="1.6"/></svg>')  # fmt: skip


def _hist_svg(rs: list[float], w: int = 900, h: int = 160) -> str:
    if not rs:
        return "<p class='muted'>No closed trades.</p>"
    edges = np.arange(math.floor(min(rs)), math.ceil(max(rs)) + 0.5, 0.5)
    if edges.size < 2:
        edges = np.array([min(rs) - 0.5, max(rs) + 0.5])
    counts, edges = np.histogram(rs, bins=edges)
    top = max(int(counts.max()), 1)
    bw = w / len(counts)
    bars = []
    for i, c in enumerate(counts):
        bh = c / top * (h - 24)
        colour = "#1f9d55" if edges[i] >= 0 else "#d64545"
        bars.append(f'<rect x="{i * bw + 1:.1f}" y="{h - 16 - bh:.1f}" width="{bw - 2:.1f}" height="{bh:.1f}" '
                    f'fill="{colour}"><title>{edges[i]:+.1f}R to {edges[i + 1]:+.1f}R: {c}</title></rect>')  # fmt: skip
    return (f'<svg viewBox="0 0 {w} {h}" role="img">{"".join(bars)}<text x="0" y="{h - 2}" font-size="11">'
            f'{edges[0]:+.1f}R</text><text x="{w - 40}" y="{h - 2}" font-size="11">{edges[-1]:+.1f}R</text></svg>')  # fmt: skip


def _heatmap(monthly: dict[str, float]) -> str:
    if not monthly:
        return ""
    years = sorted({k[:4] for k in monthly})
    rows = ["<tr><th>Year</th>" + "".join(f"<th>{m}</th>" for m in
            ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")) + "</tr>"]  # fmt: skip
    for y in years:
        cells = []
        for mo in range(1, 13):
            v = monthly.get(f"{y}-{mo:02d}")
            if v is None:
                cells.append("<td></td>")
                continue
            a = min(abs(v) / 0.05, 1.0) * 0.8 + 0.1
            bg = f"rgba(31,157,85,{a:.2f})" if v >= 0 else f"rgba(214,69,69,{a:.2f})"
            cells.append(f'<td style="background:{bg}">{v * 100:+.1f}</td>')
        rows.append(f"<tr><td>{y}</td>{''.join(cells)}</tr>")
    return f'<table class="hm">{"".join(rows)}</table>'


def to_html(doc: dict[str, Any]) -> str:
    m, v, c = doc["metrics"], doc["verdict"], doc["costs"]
    e = doc["equity"]["equity"]
    peak = np.maximum.accumulate(np.asarray(e)) if e else np.array([])
    dd = (-(1 - np.asarray(e) / peak) * 100).tolist() if e else []
    names = ", ".join(s["name"] for s in doc["strategies"])
    bench = doc.get("benchmarks", {})
    rnd, bh = bench.get("random") or {}, bench.get("buy_and_hold") or {}
    esc = html.escape
    tiles = [("Total return", _pct(m.get("total_return"))), ("Max drawdown", _pct(-(m.get("max_drawdown") or 0))),
             ("Win rate", _pct(m.get("win_rate"), 0).lstrip("+")), ("Trades", str(m.get("trades", 0))),
             ("Expectancy", f"{_num(m.get('expectancy_r'))} R"), ("Profit factor", _num(m.get("profit_factor"))),
             ("Sharpe", _num(m.get("sharpe"))), ("Costs ate", _pct(m.get("cost_share"), 0).lstrip("+") + " of gross")]  # fmt: skip
    rows = [("CAGR", _pct(m.get("cagr"))), ("Sortino", _num(m.get("sortino"))), ("Calmar", _num(m.get("calmar"))),
            ("Longest drawdown", f"{_num(m.get('max_drawdown_days'), 0)} days"), ("Ulcer index", _num(m.get("ulcer_index"))),
            ("Average win / loss", f"{_num(m.get('avg_win'))} / {_num(m.get('avg_loss'))}"),
            ("Trades per month", _num(m.get("trades_per_month"))), ("Time in market", _pct(m.get("time_in_market"), 0).lstrip("+")),
            ("Worst month", f"{_pct(m.get('worst_month'))} ({m.get('worst_month_label') or '–'})"),
            ("Longest losing streak", str(m.get("longest_losing_streak", 0)))]  # fmt: skip
    cost_rows = "".join(
        f"<tr><td>{k.replace('_', ' ').capitalize()}</td><td>{_num(val)}</td></tr>" for k, val in c.items()
    )
    rej = "".join(f"<tr><td>{esc(k)}</td><td>{n}</td></tr>" for k, n in doc.get("rejections", {}).items())
    parts = [
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Backtest: {esc(names)}</title>",
        f"<style>{_CSS}</style></head><body>",
        f"<h1>{esc(names)}</h1><div class='muted'>{esc(', '.join(doc['symbols']))} · {doc['timeframe']} · "
        f"{doc['start'][:10]} to {doc['end'][:10]} · fingerprint {doc['fingerprint']}</div>",
        f"<div class='verdict {v['level']}'>{esc(v['text'])}</div>",
        "<div class='grid'>" + "".join(f"<div class='tile'><span class='muted'>{a}</span><b>{b}</b></div>" for a, b in tiles) + "</div>",
        "<h2>Equity (open trades included)</h2>", _line_svg(e),
        "<h2>Drawdown</h2>", _line_svg(dd, h=120, colour="#d64545", fill=True),
        "<h2>Compared with</h2><table><tr><th>Benchmark</th><th>Return</th><th>Note</th></tr>"
        f"<tr><td>Buy and hold</td><td>{_pct(bh.get('total_return'))}</td><td>max drawdown {_pct(-(bh.get('max_drawdown') or 0))}</td></tr>"
        f"<tr><td>Random entries, same exits ({rnd.get('runs', 0)} runs)</td><td>{_pct(rnd.get('median'))} median</td>"
        f"<td>strategy beat {_pct(rnd.get('beaten_share'), 0).lstrip('+')} of runs</td></tr></table>",
        "<h2>Monthly returns (%)</h2>", _heatmap(m.get("monthly_returns", {})),
        "<h2>Trades by result (R)</h2>", _hist_svg([t["r"] for t in doc["trades"] if t.get("r") is not None]),
        "<h2>Where the money went</h2><table><tr><th>Cost</th><th>Amount</th></tr>" + cost_rows
        + f"<tr><td><b>Gross (before costs)</b></td><td><b>{_num(m.get('gross_pnl'))}</b></td></tr>"
        + f"<tr><td><b>Net (after costs)</b></td><td><b>{_num(m.get('net_pnl'))}</b></td></tr></table>",
        "<h2>More numbers</h2><table>" + "".join(f"<tr><td>{a}</td><td>{b}</td></tr>" for a, b in rows) + "</table>",
    ]  # fmt: skip
    if rej:
        parts.append("<h2>Trades your risk rules refused</h2><table>" + rej + "</table>")
    if doc.get("replay"):
        parts.append(f"<h2>Look-ahead check</h2><p>{esc(doc['replay'])}</p>")
    parts.append(
        "<h2>Notes</h2><ul>" + "".join(f"<li>{esc(n)}</li>" for n in doc["notes"]) + "</ul></body></html>"
    )
    return "\n".join(parts)


def save(doc: dict[str, Any], folder: Path) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    ids = "-".join(s["id"] for s in doc["strategies"]) or "backtest"
    stem = f"{ids}-{doc['timeframe']}-{doc['fingerprint'][:8]}"
    j, h = folder / f"{stem}.json", folder / f"{stem}.html"
    j.write_text(json.dumps(doc, indent=1, default=_json_default), encoding="utf-8")
    h.write_text(to_html(doc), encoding="utf-8")
    return j, h


def _json_default(x: Any) -> Any:
    if isinstance(x, datetime):
        return x.isoformat()
    if isinstance(x, float) and not math.isfinite(x):
        return None
    return str(x)
