"""Regime evaluation (T11): do the regime labels describe what happens next?

For every bar, the label known at that bar (classifier is causal) is compared with the next ``h`` bars:

* forward efficiency ratio: net move / path length over the next h bars (1 = straight line, about 0.1-0.3 noise);
  trend labels should show more of it than range labels;
* forward move in the trend's direction, in ATR units, and how often it went that way;
* forward volatility: mean true range of the next h bars / the median true range of the whole sample; it should rise
  from the "low" to the "extreme" volatility state.

Samples are taken every h bars so windows don't overlap. The thresholds are the fixed practitioner values in
``regime.classifier``, chosen before looking at this data and not tuned on it, so every bar is out-of-sample.

    python -m app.analysis.regime_study --timeframe H1 --years 3 --out ../docs/studies/regime-stats.md
"""

from __future__ import annotations

import argparse
import asyncio
import math
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from app.analysis.regime import VOL_STATES, classify
from app.analysis.structure.base import Bars
from app.analysis.study import _load, _load_crypto

H = 20
LABELS = ("trend_up", "trend_down", "range", "unclear", "chaotic")


def regime_stats(df: pd.DataFrame, digits: int = 5, h: int = H) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(by regime label, by volatility state) tables of forward behaviour."""
    b = Bars.from_frame(df, digits)
    r = classify(b)
    n = len(b)
    c = b.c
    tr = np.maximum(b.h, np.r_[c[0], c[:-1]]) - np.minimum(b.l, np.r_[c[0], c[:-1]])
    med_tr = float(np.median(tr[1:])) or 1.0
    t_idx = [int(i) for i in np.arange(300, n - h, h)]  # skip indicator warm-up; non-overlapping windows
    rows = []
    for t in t_idx:
        path = float(np.abs(np.diff(c[t : t + h + 1])).sum())
        net = float(c[t + h] - c[t])
        a = float(b.atr_at(t)) or 1.0
        rows.append({"label": r.label(t), "vol": r.volatility[t], "dir": int(r.direction[t]),
                     "fer": abs(net) / path if path else 0.0, "move_atr": net / a,
                     "fvol": float(tr[t + 1 : t + h + 1].mean()) / med_tr})  # fmt: skip
    x = pd.DataFrame(rows)
    by_label = []
    for lab in ("all", *LABELS):
        g = x if lab == "all" else x[x["label"] == lab]
        if g.empty:
            continue
        d = g["dir"].where(g["dir"] != 0, np.nan) if lab.startswith("trend") else None
        signed = (g["move_atr"] * d).dropna() if d is not None else pd.Series(dtype=float)
        by_label.append({
            "regime": lab, "n": len(g), "share": len(g) / len(x),
            "fwd_eff": g["fer"].mean(), "fwd_eff_se": g["fer"].std(ddof=1) / math.sqrt(len(g)) if len(g) > 1 else math.nan,
            "with_trend_atr": signed.mean() if len(signed) else math.nan,
            "with_trend_se": signed.std(ddof=1) / math.sqrt(len(signed)) if len(signed) > 1 else math.nan,
            "with_trend_hit": float((signed > 0).mean()) if len(signed) else math.nan,
        })  # fmt: skip
    by_vol = [{"volatility": v, "n": int((x["vol"] == v).sum()), "fwd_vol": x.loc[x["vol"] == v, "fvol"].mean()}
              for v in VOL_STATES if (x["vol"] == v).any()]  # fmt: skip
    return pd.DataFrame(by_label), pd.DataFrame(by_vol)


def _f(v: float, nd: int = 2, sign: bool = False) -> str:
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return ""
    return f"{v:+.{nd}f}" if sign else f"{v:.{nd}f}"


def report(
    results: dict[str, tuple[pd.DataFrame, pd.DataFrame]], timeframe: str, start: datetime, end: datetime
) -> str:
    out = [
        "# Regime evaluation (T11)",
        "",
        f"Generated {datetime.now(UTC):%Y-%m-%d}, {timeframe} bars, {start:%Y-%m-%d} to {end:%Y-%m-%d}. "
        f"For the label known at a bar, what the next {H} bars did (windows don't overlap). Thresholds were fixed "
        "before looking at this data (not tuned on it), so this is out-of-sample.",
        "",
        "- `fwd_eff`: net move / path length over the next bars (higher = cleaner directional move). Trend labels "
        "should beat range labels.",
        "- `with_trend`: move in the labelled trend's direction, in ATR units, and how often it went that way.",
        "- `fwd_vol`: average bar range over the next bars / the market's median bar range. It should rise from "
        "low to extreme.",
        "",
        "These describe the past on these markets only; T14 walk-forward is where thresholds may be tuned.",
    ]
    for name, (lab, vol) in results.items():
        out += ["", f"## {name}", "", "| regime | n | share | fwd_eff | ± | with_trend (ATR) | ± | hit |",
                "|---|---|---|---|---|---|---|---|"]  # fmt: skip
        for _, r in lab.iterrows():
            out.append(f"| {r['regime']} | {int(r['n'])} | {r['share']:.0%} | {_f(r['fwd_eff'], 3)} | "
                       f"{_f(r['fwd_eff_se'], 3)} | {_f(r['with_trend_atr'], 2, True)} | {_f(r['with_trend_se'])} | "
                       f"{'' if not math.isfinite(r['with_trend_hit']) else f'{r['with_trend_hit']:.0%}'} |")  # fmt: skip
        out += ["", "| volatility | n | fwd_vol |", "|---|---|---|"]
        out += [f"| {r['volatility']} | {int(r['n'])} | {_f(r['fwd_vol'])} |" for _, r in vol.iterrows()]
    return "\n".join(out) + "\n"


def main(argv: Sequence[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--symbols", nargs="*", default=["XAUUSD", "EURUSD", "US30"])
    p.add_argument("--crypto", nargs="*", default=["BTC/USDT"])
    p.add_argument("--timeframe", default="H1")
    p.add_argument("--years", type=float, default=3.0)
    p.add_argument("--out", type=Path, default=Path("../docs/studies/regime-stats.md"))
    args = p.parse_args(argv)
    data, start, end = asyncio.run(_load(args.symbols, args.timeframe, args.years))
    if args.crypto:
        data |= asyncio.run(_load_crypto(args.crypto, args.timeframe, start, end))
    results = {name: regime_stats(df, digits) for name, (df, _asset, digits) in data.items()}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report(results, args.timeframe, start, end), encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
