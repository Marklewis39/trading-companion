"""Danger detectors (T18): each looks for one way a pretty track record hides a large risk.

A detector returns a score from 0 (no sign) to 1 (clear sign), a plain-language sentence and the trades that show
it. ``measured`` is False when the history does not contain what the check needs; that is never read as "safe".
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

from app.copytrade.equity import Curve, max_drawdown, sec
from app.copytrade.models import TraderHistory, TraderTrade

RED, AMBER = 0.7, 0.4
EVIDENCE = 8


@dataclass
class Finding:
    key: str
    name: str
    score: float
    text: str
    critical: bool = True  # can wipe an account (False: a caution)
    measured: bool = True
    evidence: list[str] = field(default_factory=list)  # trade ids

    @property
    def level(self) -> str:
        if not self.measured:
            return "unknown"
        return "red" if self.score >= RED else "amber" if self.score >= AMBER else "green"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self) | {"level": self.level, "score": round(self.score, 3)}


def ramp(x: float, lo: float, hi: float) -> float:
    return float(min(max((x - lo) / (hi - lo), 0.0), 1.0))


@dataclass
class Context:
    h: TraderHistory
    curve: Curve
    by_open: list[TraderTrade] = field(init=False)
    closed: list[TraderTrade] = field(init=False)
    peers: dict[str, list[TraderTrade]] = field(init=False)  # same symbol and side, open when this one opened
    size: dict[str, float] = field(init=False)  # lots per equity, relative to the symbol's usual size

    def __post_init__(self) -> None:
        self.by_open = sorted(self.h.trades, key=lambda t: (t.opened, t.id))
        self.closed = self.h.closed
        self.peers = {}
        live: dict[tuple[str, int], list[TraderTrade]] = defaultdict(list)
        for t in self.by_open:
            key = (t.symbol, t.side)
            live[key] = [p for p in live[key] if p.closed is None or p.closed > t.opened]
            self.peers[t.id] = list(live[key])
            live[key].append(t)
        raw = {t.id: t.lots / max(self.curve.equity_at(sec(t.opened) - 1), 1e-9) for t in self.by_open}
        groups: dict[str, list[float]] = defaultdict(list)
        for t in self.by_open:
            groups[t.symbol].append(raw[t.id])
        med = {s: float(np.median(v)) for s, v in groups.items()}
        self.size = {t.id: raw[t.id] / med[t.symbol] for t in self.by_open}


def martingale(c: Context) -> Finding:
    """Bigger after losses: next to wins, with the length of the losing streak, or when adding to a losing trade."""
    f = Finding(
        "martingale", "Martingale (bigger after losses)", 0.0, "Trade size does not grow after losses."
    )
    ends = c.closed
    k = streak = 0
    xs: list[int] = []
    ys: list[float] = []
    after_loss: list[TraderTrade] = []
    after_win: list[TraderTrade] = []
    for t in c.by_open:
        while k < len(ends) and (e := ends[k].closed) is not None and e <= t.opened:
            streak = streak + 1 if ends[k].net < 0 else 0
            k += 1
        if k == 0 or c.peers[t.id]:
            continue
        xs.append(min(streak, 8))
        ys.append(math.log(c.size[t.id]))
        (after_loss if streak else after_win).append(t)
    ratio = slope = t_stat = 0.0
    if len(after_loss) >= 8 and len(after_win) >= 8:
        ratio = float(
            np.median([c.size[t.id] for t in after_loss]) / np.median([c.size[t.id] for t in after_win])
        )
        x, y = np.array(xs, float), np.array(ys)
        dx = x - x.mean()
        slope = float(dx @ y / (dx @ dx))
        resid = y - y.mean() - slope * dx
        se = math.sqrt(max(float(resid @ resid), 1e-12) / max(len(x) - 2, 1) / float(dx @ dx))
        t_stat = slope / se
        if t_stat > 3:
            f.score = ramp(max(ratio, math.exp(slope)), 1.1, 1.5)
            big = sorted(after_loss, key=lambda t: -c.size[t.id])
            f.evidence = [t.id for t in big[:EVIDENCE]]
            f.text = (f"After a loss, trades are {ratio:.1f}x the size of trades after a win, and grow about "
                      f"{math.exp(slope) - 1:.0%} with every loss in a row. One bad streak can wipe the account.")  # fmt: skip
    steps = [(t, t.lots / max(p.lots for p in c.peers[t.id])) for t in c.by_open
             if c.peers[t.id] and _adverse(t, c.peers[t.id][-1])]  # fmt: skip
    if len(steps) >= 5:
        grow = float(np.mean([s for _, s in steps]))
        share = float(np.mean([s > 1.05 for _, s in steps]))
        s = ramp(grow, 1.1, 1.4) * ramp(share, 0.3, 0.6)
        if s > f.score:
            f.score = s
            f.evidence = [t.id for t, r in steps if r > 1.05][:EVIDENCE]
            f.text = (f"When a trade goes wrong, more is added at a bigger size each time ({grow:.1f}x on average). "
                      "One strong trend can wipe the account.")  # fmt: skip
    f.measured = f.score > 0 or len(steps) >= 5 or (len(after_loss) >= 8 and len(after_win) >= 8)
    if not f.measured:
        f.text = "Too few trades to compare sizes after wins and losses."
    return f


def _adverse(t: TraderTrade, prev: TraderTrade) -> bool:
    """``t`` was opened at a price where ``prev`` was losing."""
    return (t.open_price - prev.open_price) * prev.side < -1e-4 * prev.open_price * 0.5


def grid(c: Context) -> Finding:
    """Three or more open trades in one direction at evenly spaced prices."""
    hits = []
    for t in c.by_open:
        levels = np.unique([p.open_price for p in c.peers[t.id]] + [t.open_price])
        if len(levels) < 3:
            continue
        gaps = np.diff(levels)
        if gaps.std() / gaps.mean() < 0.2:
            hits.append(t.id)
    share = len(hits) / len(c.by_open)
    deep = max((len(c.peers[t.id]) + 1 for t in c.by_open), default=0)
    s = ramp(share, 0.03, 0.15) if len(hits) >= 5 else 0.0
    text = (f"{len(hits)} trades belong to a grid: several open at once, evenly spaced (up to {deep} together). It earns "
            "small amounts in a range and loses everything in a strong trend." if s >= AMBER
            else "No ladder of evenly spaced trades.")  # fmt: skip
    return Finding("grid", "Grid trading", s, text, evidence=hits[:EVIDENCE])


def averaging_down(c: Context) -> Finding:
    hits = [t.id for t in c.by_open if any(_adverse(t, p) for p in c.peers[t.id])]
    share = len(hits) / len(c.by_open)
    s = ramp(share, 0.05, 0.3) if len(hits) >= 5 else 0.0
    text = (f"{share:.0%} of trades add to a position that is already losing, so one wrong idea becomes a large loss."
            if s >= AMBER else "Rarely or never adds to a losing trade.")  # fmt: skip
    return Finding("averaging_down", "Adding to losing trades", s, text, evidence=hits[:EVIDENCE])


def no_stop(c: Context) -> Finding:
    f = Finding("no_stop", "No stop-loss", 0.0, "Most trades have a stop-loss.")
    losses = [-t.net for t in c.closed if t.net < 0]
    avg = float(np.mean(losses)) if losses else 0.0
    if c.h.stops_known:
        bare = [t for t in c.h.trades if t.stop is None and not t.stopped_out]
        share = len(bare) / len(c.h.trades)
        f.score = ramp(share, 0.2, 0.6)
        if f.score >= AMBER:
            worst = sorted(bare, key=lambda t: c.curve.mae.get(t.id, 0.0))
            f.evidence = [t.id for t in worst[:EVIDENCE]]
            f.text = f"{share:.0%} of trades have no stop-loss on record, so nothing limits a single loss."
    if c.curve.priced and avg > 0:
        deep = [t for t in c.h.trades if -c.curve.mae.get(t.id, 0.0) > 5 * avg]
        s = ramp(len(deep) / len(c.h.trades), 0.01, 0.06)
        if s > f.score:
            f.score, f.evidence = s, [t.id for t in deep[:EVIDENCE]]
            f.text = f"{len(deep)} trades were held while losing more than 5 times the average loss: no working stop-loss."
    elif not c.h.stops_known:
        f.measured, f.text = False, "This file does not say whether trades had a stop-loss."
    return f


def hidden_drawdown(c: Context) -> Finding:
    """The balance looks smooth because losing trades are kept open."""
    eq, bal = max_drawdown(c.curve.index), max_drawdown(c.curve.index_balance)
    gap = eq - bal
    floating = float(c.curve.floating[-1]) if c.h.open else 0.0
    last = max(float(c.curve.balance[-1]), 1e-9)
    s = max(ramp(gap, 0.05, 0.2) if eq > 1.5 * bal else 0.0, ramp(-floating / last, 0.05, 0.2))
    full = c.h.open_known and len(c.curve.priced) == len(c.curve.book)
    if s >= AMBER:
        text = (f"With open trades included the account fell {eq:.0%}, but closed trades show only {bal:.0%}: "
                "losses are kept open, out of sight.")  # fmt: skip
        if floating < -0.05 * last:
            text += (
                f" Open trades are losing {-floating / last:.0%} of the balance at the end of this history."
            )
    elif full:
        text = f"Open trades hide little: the largest fall is {eq:.0%} with them and {bal:.0%} without."
    elif not c.h.open_known:
        text = "Not fully checked: this file leaves out trades that are still open, and those may be losing."
    else:
        text = "Not fully checked: market prices are missing for some symbols, so losses in open trades may be hidden."
    worst = sorted(c.h.trades, key=lambda t: c.curve.mae.get(t.id, 0.0))[:EVIDENCE] if s >= AMBER else []
    return Finding("hidden_drawdown", "Hidden losses in open trades", s, text, measured=full or s >= AMBER,
                   evidence=[t.id for t in worst])  # fmt: skip


def disposition(c: Context) -> Finding:
    """Losers kept, winners cut: holding times, and gains versus losses realised whenever something is closed."""
    f = Finding(
        "disposition",
        "Holds losers, cuts winners",
        0.0,
        "Losing trades are not kept longer than winners.",
        critical=False,
    )
    win = [_hold(t) for t in c.closed if t.net > 0]
    lose = [_hold(t) for t in c.closed if t.net < 0]
    if len(win) < 10 or len(lose) < 5:
        f.measured, f.text = False, "Too few winning or losing trades to compare holding times."
        return f
    ratio = float(np.mean(lose)) / max(float(np.mean(win)), 1.0)
    f.score = ramp(ratio, 1.3, 2.4)
    rg = rl = pg = pl = 0
    live: list[TraderTrade] = []
    opens = iter(c.by_open)
    nxt = next(opens, None)
    for t in c.closed:
        assert t.closed is not None
        while nxt is not None and nxt.opened <= t.closed:
            live.append(nxt)
            nxt = next(opens, None)
        live = [o for o in live if o.closed is None or o.closed >= t.closed]
        rg, rl = rg + (t.net > 0), rl + (t.net < 0)
        for o in live:
            if o.id == t.id:
                continue
            paper = (float(c.curve.book[o.symbol].at(sec(t.closed))) - o.open_price) * o.side
            pg, pl = pg + (paper > 0), pl + (paper < 0)
    if pg + pl >= 30:
        diff = rg / max(rg + pg, 1) - rl / max(rl + pl, 1)
        f.score = max(f.score, ramp(diff, 0.1, 0.4))
    if f.score >= AMBER:
        f.text = (f"Losing trades are held {ratio:.1f}x as long as winning ones: gains are taken early and losses "
                  "are left to grow.")  # fmt: skip
        f.evidence = [
            t.id for t in sorted((t for t in c.closed if t.net < 0), key=_hold, reverse=True)[:EVIDENCE]
        ]
    return f


def _hold(t: TraderTrade) -> float:
    return (t.closed - t.opened).total_seconds() if t.closed is not None else 0.0


def leverage(c: Context) -> Finding:
    top = float(c.curve.leverage.max())
    s = ramp(top, 6, 16)
    i = int(np.argmax(c.curve.leverage))
    at = c.curve.times[i]
    ids = [t.id for t in c.by_open if sec(t.opened) <= at and (t.closed is None or sec(t.closed) > at)]
    text = (f"At its highest, open trades were worth {top:.0f} times the account. A {100 / top:.1f}% move against them "
            "would have lost everything." if s >= AMBER else f"Open trades were worth at most {top:.1f} times the account.")  # fmt: skip
    return Finding("leverage", "High leverage", s, text, evidence=ids[:EVIDENCE] if s >= AMBER else [])


def manipulation(c: Context) -> Finding:
    """Fresh money after a fall, or an account emptied and started again: the balance chart looks better than it is."""
    cv = c.curve
    begins = c.by_open[0].opened
    rescue = restart = 0
    for fl in sorted(c.h.flows, key=lambda f: f.time):
        if fl.amount <= 0 or fl.time <= begins:
            continue
        i = int(np.searchsorted(cv.times, sec(fl.time)))
        before = max(float(cv.equity[i]) - fl.amount, 0.0)
        dd = 1 - float(cv.index[i]) / float(cv.index[: i + 1].max())
        if dd > 0.6 and before < 0.1 * fl.amount:
            restart += 1
        elif dd > 0.15 and fl.amount > 0.25 * before:
            rescue += 1
    s = 1.0 if restart else min(rescue * 0.45, 0.9)
    text = "No deposits that cover up a fall."
    if restart:
        text = f"The account was almost emptied and refilled {restart} time(s). The old losses belong to this record."
    elif rescue:
        text = f"Large deposits arrived {rescue} time(s) right after a fall, which makes the balance chart look better than it is."
    return Finding("manipulation", "Deposits that hide losses", s, text)


def drift(c: Context) -> Finding:
    """The second half of the record trades differently from the first."""
    f = Finding("drift", "Style has changed", 0.0, "Trades the same way now as at the start.", critical=False)
    n = len(c.by_open)
    if n < 60:
        f.measured, f.text = False, "Too few trades to compare the first and second half."
        return f
    a, b = c.by_open[: n // 2], c.by_open[n // 2 :]
    syms = {t.symbol for t in c.by_open}
    tv = 0.5 * sum(
        abs(sum(t.symbol == s for t in a) / len(a) - sum(t.symbol == s for t in b) / len(b)) for s in syms
    )
    hold = _change([_hold(t) for t in a if t.closed], [_hold(t) for t in b if t.closed])
    size = _change([c.size[t.id] for t in a], [c.size[t.id] for t in b])
    parts = {
        "markets traded": ramp(tv, 0.3, 0.7),
        "holding time": ramp(hold, 1.5, 4),
        "trade size": ramp(size, 1.5, 3),
    }
    f.score = max(parts.values())
    if f.score >= AMBER:
        changed = " and ".join(k for k, v in parts.items() if v >= AMBER)
        f.text = f"The {changed} changed between the first and second half, so the early results may no longer apply."
    return f


def _change(a: list[float], b: list[float]) -> float:
    """How many times larger the typical value became, in either direction (1 = no change)."""
    if not a or not b:
        return 1.0
    x, y = max(float(np.median(a)), 1e-12), max(float(np.median(b)), 1e-12)
    return max(x / y, y / x)


def win_rate_trap(c: Context) -> Finding:
    f = Finding("win_rate_trap", "Win-rate trap", 0.0, "Average win and average loss are in balance.")
    win = [t.net for t in c.closed if t.net > 0]
    lose = [-t.net for t in c.h.trades if t.net < 0]  # losers still open count: that is how the trap hides
    n = len(win) + len(lose)
    if n < 20:
        f.measured, f.text = False, "Too few trades to judge the win rate."
        return f
    wr = len(win) / n
    if not lose:
        f.score, f.text = (
            0.6,
            f"All {n} trades won. Nobody avoids losses for ever: the first one may be very large.",
        )
        return f
    ratio = float(np.mean(lose) / np.mean(win)) if win else 0.0
    f.score = math.sqrt(ramp(wr, 0.7, 0.87) * ramp(ratio, 1.5, 3.0))
    if f.score >= AMBER:
        f.text = (f"Wins {wr:.0%} of the time, but an average loss is {ratio:.1f}x an average win: a few losses erase "
                  "months of small gains.")  # fmt: skip
        f.evidence = [t.id for t in sorted(c.h.trades, key=lambda t: t.net)[:EVIDENCE]]
    return f


DETECTORS: tuple[Callable[[Context], Finding], ...] = (
    martingale, grid, averaging_down, no_stop, hidden_drawdown, leverage, win_rate_trap, manipulation, disposition, drift,
)  # fmt: skip


def run_all(h: TraderHistory, curve: Curve) -> list[Finding]:
    c = Context(h, curve)
    return [d(c) for d in DETECTORS]
