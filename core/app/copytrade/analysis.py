"""The trader card (T18): skill or luck, danger signs, and a Copy / Watch / Avoid verdict with its reasons.

Skill is judged on daily time-weighted returns with open trades included: the chance the true Sharpe ratio is above
zero (PSR), or above what the best of N traders shows by luck when the trader was picked from a list (DSR). Copying
size comes from the goal planner's Monte Carlo on the same daily returns, with the past average halved.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pandas as pd

from app.copytrade import detectors as d
from app.copytrade.equity import Curve, build, daily, max_drawdown
from app.copytrade.models import TraderHistory
from app.lab import stats
from app.lab.metrics import drawdowns, longest_losing_streak, sharpe, sortino
from app.planner.goal.montecarlo import TradeSource, simulate_goal

MIN_MONTHS, GOOD_MONTHS, MIN_TRADES, MIN_PSR = 12, 24, 100, 0.95
MAX_DD = 0.35  # a deeper fall than this is never "Copy"
SHARES = (0.02, 0.05, 0.1, 0.15, 0.2)  # most of the account one trader may ever get: 20%
ACCOUNT_LOSS, LOSS_ODDS, HAIRCUT = 0.02, 0.05, 0.5  # one trader may cost the whole account 2% a year
DISCLAIMER = ("Past results do not predict future ones, and traders at the top of a list often fall back. "
              "This is analysis, not advice: whether to copy anyone is your decision.")  # fmt: skip


def analyse(h: TraderHistory, bars: dict[str, tuple[pd.DataFrame, int]] | None = None, *, screened: int = 1,
            now: datetime | None = None) -> dict[str, Any]:  # fmt: skip
    """``screened``: how many traders were looked at before choosing this one."""
    curve = build(h, bars)
    found = d.run_all(h, curve)
    m = metrics(h, curve, screened)
    score, verdict, reasons, gates = judge(m, found)
    return {
        "verdict": verdict, "score": score, "reasons": reasons, "gates": gates, "metrics": m,
        "detectors": [f.to_dict() for f in sorted(found, key=lambda f: -f.score if f.measured else 0.01)],
        "chart": chart(curve), "copy": copy_size(curve, verdict), "screened": screened,
        "source": h.source, "currency": h.currency, "notes": notes(h, curve), "disclaimer": DISCLAIMER,
        "analysed_at": (now or datetime.now(UTC)).isoformat(),
    }  # fmt: skip


def metrics(h: TraderHistory, curve: Curve, screened: int = 1) -> dict[str, Any]:
    index = daily(curve, curve.index)
    r = index.pct_change().dropna().to_numpy(float)
    nets = [t.net for t in h.closed]
    win, lose = [x for x in nets if x > 0], [-x for x in nets if x < 0]
    days = float(curve.times[-1] - curve.times[0]) / 86400
    months = days / (365.25 / 12)
    total = float(curve.index[-1] - 1)
    cagr = (1 + total) ** (365.25 / days) - 1 if days >= 90 else None  # too short to call a yearly rate
    depth = max_drawdown(curve.index)
    _, _, dd_days = drawdowns(index)
    monthly = index.groupby(index.index.strftime("%Y-%m")).last()
    ret = monthly.pct_change()
    ret.iloc[0] = monthly.iloc[0] / float(index.iloc[0]) - 1
    skew, kurt = stats.moments(ret.to_numpy(float))
    psr = stats.psr(r)
    dsr = stats.dsr(r, screened, 1 / max(len(r) - 1, 1))[0] if screened > 1 else psr
    need = stats.min_track_record(r) * 12 / stats.ANNUAL  # months of 21 trading days
    holds = [(t.closed - t.opened).total_seconds() / 3600 for t in h.closed if t.closed is not None]
    ulcer = math.sqrt(float(np.mean(((1 - index / index.cummax()).to_numpy() * 100) ** 2)))
    return {
        "months": months, "trades": len(nets), "open_trades": len(h.open), "total_return": total, "cagr": cagr,
        "max_drawdown": depth, "max_drawdown_balance": max_drawdown(curve.index_balance), "max_drawdown_days": dd_days,
        "sharpe": sharpe(r), "sortino": sortino(r), "calmar": cagr / depth if cagr is not None and depth > 0 else None,
        "recovery_factor": total / depth if depth > 0 else None, "ulcer_index": ulcer,
        "psr": psr, "dsr": dsr, "months_needed": need if math.isfinite(need) else None,
        "win_rate": len(win) / len(nets), "profit_factor": sum(win) / sum(lose) if lose else None,
        "avg_win": float(np.mean(win)) if win else None, "avg_loss": -float(np.mean(lose)) if lose else None,
        "expectancy": float(np.mean(nets)), "longest_losing_streak": longest_losing_streak(nets),
        "profitable_months": float((ret > 0).mean()), "skew": skew, "kurtosis": kurt,
        "avg_hold_hours": float(np.mean(holds)), "max_leverage": float(curve.leverage.max()),
        "deposits": h.start_balance + sum(f.amount for f in h.flows if f.amount > 0),
        "withdrawals": -sum(f.amount for f in h.flows if f.amount < 0), "net_profit": float(sum(nets)),
        "monthly_returns": {str(k): float(v) for k, v in ret.items()},
    }  # fmt: skip


def judge(m: dict[str, Any], found: list[d.Finding]) -> tuple[int, str, list[str], list[dict[str, Any]]]:
    """Score, verdict, the reasons in order of importance, and the minimum requirements."""
    luck = ("Odds that the skill is real, after picking the best of several" if m["dsr"] != m["psr"]
            else "Odds that the skill is real")  # fmt: skip
    gates = [
        {
            "key": "months",
            "label": f"At least {MIN_MONTHS} months of history",
            "ok": m["months"] >= MIN_MONTHS,
        },
        {"key": "trades", "label": f"At least {MIN_TRADES} closed trades", "ok": m["trades"] >= MIN_TRADES},
        {"key": "skill", "label": f"{luck}: at least {MIN_PSR:.0%}", "ok": m["dsr"] >= MIN_PSR},
        {"key": "drawdown", "label": f"Never fell more than {MAX_DD:.0%}", "ok": m["max_drawdown"] <= MAX_DD},
    ]
    red = sorted((f for f in found if f.measured and f.critical and f.score >= d.RED), key=lambda f: -f.score)
    doubt = [f for f in found if f.measured and f not in red and f.score >= d.AMBER]
    blind = [f for f in found if not f.measured and f.critical]
    reasons = [f.text for f in red]
    lost = m["total_return"] < -0.02  # a smaller loss says nothing yet
    if lost:
        reasons.append(f"The account lost {-m['total_return']:.0%} once deposits are left out.")
    elif m["total_return"] <= 0:
        reasons.append("The account has not made money so far, once deposits are left out.")
    if m["max_drawdown"] > MAX_DD:
        reasons.append(f"At its worst the account had fallen {m['max_drawdown']:.0%} from its peak.")
    if red or lost or m["max_drawdown"] > 0.5:
        verdict = "Avoid"
    elif all(g["ok"] for g in gates) and not doubt and not blind:
        verdict = "Copy"
    else:
        verdict = "Watch"
    if m["months"] < MIN_MONTHS:
        reasons.append(
            f"Only {_span(m['months'])} of history: {MIN_MONTHS} months is the least, {GOOD_MONTHS} is better."
        )
    if m["trades"] < MIN_TRADES:
        reasons.append(f"Only {m['trades']} closed trades: {MIN_TRADES} are needed to tell skill from luck.")
    if m["dsr"] < MIN_PSR and m["total_return"] > 0:
        need = m["months_needed"]
        more = (
            f" Results like these need about {need:.0f} months to be believable."
            if need and need > m["months"]
            else ""
        )
        reasons.append(f"The results could still be luck: {m['dsr']:.0%} odds that the skill is real.{more}")
    reasons += [f.text for f in doubt] + [f.text for f in blind]
    if verdict == "Copy":
        reasons = [f"{m['months']:.0f} months and {m['trades']} trades, {m['dsr']:.0%} odds that the skill is real.",
                   f"The largest fall was {m['max_drawdown']:.0%}, open trades included.",
                   "The danger checks found no problem."]  # fmt: skip

    calmar = m["calmar"] if m["calmar"] is not None else 0.0
    skill = (40 * d.ramp(m["dsr"], 0.5, 0.97) + 15 * d.ramp(m["months"], 3, GOOD_MONTHS) + 10 * d.ramp(m["trades"], 20, 200)
             + 20 * (1 - d.ramp(m["max_drawdown"], 0.05, 0.4)) + 15 * d.ramp(calmar, 0, 1.5))  # fmt: skip
    worst = max((f.score for f in found if f.measured and f.critical), default=0.0)
    caution = max((f.score for f in found if f.measured and not f.critical), default=0.0)
    score = skill * (1 - 0.85 * d.ramp(worst, 0.2, 0.9)) * (1 - 0.2 * caution)
    cap = {"Avoid": 39, "Watch": 69, "Copy": 100}[verdict]
    return round(min(score, cap)), verdict, reasons, gates


def _span(months: float) -> str:
    n = round(months)
    return "a few weeks" if n < 1 else "1 month" if n == 1 else f"{n} months"


def copy_size(curve: Curve, verdict: str) -> dict[str, Any]:
    """How much of an account could follow this trader: the largest share (20% at most) that leaves no more than a 5%
    chance of costing the whole account 2% within a year."""
    if verdict != "Copy":
        why = ("No money: the danger signs come first." if verdict == "Avoid"
               else "No real money yet: follow on paper until the open questions are settled.")  # fmt: skip
        return {"share": 0.0, "text": why}
    r = daily(curve, curve.index).pct_change().dropna().to_numpy(float)
    unit = float(np.abs(r).mean())
    src = TradeSource.from_r(r / unit, 5 / 7, haircut=HAIRCUT, name="trader")
    limit = ACCOUNT_LOSS
    sim = simulate_goal(
        src, [unit * s for s in SHARES], horizon_days=365, target=math.inf, max_loss=limit, paths=4_000
    )
    odds = [sim.at(k).p_loss_limit for k in range(len(SHARES))]
    fit = [s for s, p in zip(SHARES, odds, strict=True) if p <= LOSS_ODDS]
    share = max(fit, default=0.0)
    if not share:
        return {"share": 0.0, "text": f"Even {SHARES[0]:.0%} of an account has more than a {LOSS_ODDS:.0%} chance of costing "
                                      f"it {limit:.0%} in a year. Follow on paper only."}  # fmt: skip
    k = SHARES.index(share)
    return {"share": share, "p_loss": odds[k], "text":
            f"At most {share:.0%} of an account: the chance that copying costs the whole account {limit:.0%} within a year "
            f"is then {f'about {odds[k]:.0%}' if odds[k] >= 0.01 else 'under 1%'}, assuming the trader does half as well as in the past."}  # fmt: skip


def chart(curve: Curve, points: int = 240) -> dict[str, list[Any]]:
    """Growth of 100 with and without open trades, deposits left out; the lowest point of every bucket is kept."""
    e, b = daily(curve, curve.index) * 100, daily(curve, curve.index_balance) * 100
    step = max(1, math.ceil(len(e) / points))
    pick = sorted(
        {int(i + np.argmin(e.to_numpy()[i : i + step])) for i in range(0, len(e), step)} | {0, len(e) - 1}
    )
    return {"dates": [e.index[i].strftime("%Y-%m-%d") for i in pick],
            "equity": [round(float(e.iloc[i]), 2) for i in pick], "balance": [round(float(b.iloc[i]), 2) for i in pick]}  # fmt: skip


def notes(h: TraderHistory, curve: Curve) -> list[str]:
    out = list(h.notes)
    missing = sorted(set(curve.book) - set(curve.priced))
    if missing:
        out.append(f"No matching price history for {', '.join(missing[:6])}{' and others' if len(missing) > 6 else ''}: "
                   "losses inside open trades there can only be estimated from the trades themselves.")  # fmt: skip
    return out
