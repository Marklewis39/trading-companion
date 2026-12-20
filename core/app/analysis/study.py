"""Pattern baseline study (T10 step 5): does price move the pattern's way more often than on random bars?

For every detection kind and direction: the forward return after the bar it became known (1, 5 and 20 bars), in ATR
units and signed by the pattern's direction, compared with the same measure on *all* bars in the same trend state
(pullback-extreme trend +1/-1) and hour of day (markets drift differently by session). ``edge`` = pattern mean - baseline mean; ``z`` = edge / standard error, counting only
events at least h bars apart (overlapping windows would overstate z). Results with fewer than 30 cases are marked as
too few to judge. Clustering in time and many patterns tested at once still mean some |z| > 2 will appear by chance.

Run on MT5 history (demo or real; read-only):

    python -m app.analysis.study --symbols XAUUSD EURUSD US30 --crypto BTC/USDT --timeframe H1 --years 3 \
        --out ../docs/studies/pattern-stats.md

Crypto pairs come from Binance's public bulk data (data.binance.vision, as in T07); no account is needed.
"""

from __future__ import annotations

import argparse
import asyncio
import math
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from app.analysis.chart_reading import Analysis, Settings, analyze
from app.analysis.features import EVIDENCE

HORIZONS = (1, 5, 20)
MIN_N = 30
SKIP = {"swing_high", "swing_low", "zigzag_high", "zigzag_low", "liquidity"}  # levels, not directional events


def forward_stats(a: Analysis, horizons: Sequence[int] = HORIZONS) -> pd.DataFrame:
    b = a.bars
    n = len(b)
    atr = np.where(np.isfinite(b.atr) & (b.atr > 0), b.atr, np.nan)
    rows = []
    fwd = {h: np.full(n, np.nan) for h in horizons}
    for h in horizons:
        if n > h:
            fwd[h][: n - h] = (b.c[h:] - b.c[: n - h]) / atr[: n - h]
    hour = (b.ts.dt.hour.to_numpy() if b.ts is not None else np.zeros(n, dtype=int)).astype(int)
    cell = (a.trend.astype(int) + 1) * 24 + hour  # trend state x hour of day
    cell_means: dict[int, np.ndarray] = {}
    for h in horizons:
        f = fwd[h]
        okf = np.isfinite(f)
        sums = np.bincount(cell[okf], weights=f[okf], minlength=72)
        cnt = np.bincount(cell[okf], minlength=72)
        with np.errstate(invalid="ignore", divide="ignore"):
            cell_means[h] = np.where(cnt > 0, sums / np.maximum(cnt, 1), 0.0)
    groups: dict[tuple[str, int], list[int]] = {}
    for d in a.detections:
        if d.kind in SKIP or d.direction == 0:
            continue
        groups.setdefault((d.kind, d.direction), []).append(d.at)
    for (kind, direction), idx in sorted(groups.items()):
        at = np.array(idx)
        row: dict[str, object] = {"kind": kind, "direction": "bullish" if direction > 0 else "bearish",
                                  "grade": EVIDENCE[kind].grade.value if kind in EVIDENCE else "", "n": len(at)}  # fmt: skip
        for h in horizons:
            keep, last = [], -(10**9)
            for i in at:  # events at least h bars apart: overlapping windows would overstate z
                if i - last >= h:
                    keep.append(i)
                    last = i
            kept = np.array(keep, dtype=int)
            ok = np.isfinite(fwd[h][kept])
            kept = kept[ok]
            x = direction * fwd[h][kept]
            # baseline: all bars with the same trend state and hour of day, weighted like the events
            cell_mean = cell_means[h]
            base = float(np.mean(direction * cell_mean[cell[kept]])) if kept.size else math.nan
            mean = float(np.mean(x)) if x.size else math.nan
            se = float(np.std(x, ddof=1) / math.sqrt(x.size)) if x.size > 1 else math.nan
            row[f"edge_{h}"] = mean - base if x.size else math.nan
            row[f"z_{h}"] = (mean - base) / se if se and se > 0 else math.nan
            row[f"hit_{h}"] = float(np.mean(x > 0)) if x.size else math.nan
        rows.append(row)
    return pd.DataFrame(rows)


def report(results: dict[str, pd.DataFrame], timeframe: str, start: datetime, end: datetime) -> str:
    out = [
        "# Pattern baseline study (T10)",
        "",
        f"Generated {datetime.now(UTC):%Y-%m-%d} from MT5 history, {timeframe} bars, {start:%Y-%m-%d} to {end:%Y-%m-%d}.",
        "",
        "For each pattern: the move over the next 1/5/20 bars in ATR units, in the pattern's direction, minus the same "
        "move on all bars in the same trend state and hour of day (`edge`), its z-score, and how often price moved the pattern's way "
        f"(`hit`). z counts only events at least h bars apart. With ~150 rows tested, a few |z| > 2 appear by chance; "
        f"treat |z| below 3 as noise. Rows with fewer than {MIN_N} cases are marked.",
        "",
        "These numbers describe the past on these markets only. They are inputs for the strategy tests (T13/T14), "
        "not trading rules.",
    ]
    for sym, df in results.items():
        out += ["", f"## {sym}", ""]
        if df.empty:
            out.append("No detections.")
            continue
        cols = [
            "kind",
            "direction",
            "grade",
            "n",
            *(f"{p}_{h}" for h in HORIZONS for p in ("edge", "z", "hit")),
        ]
        out.append("| " + " | ".join(cols) + " |")
        out.append("|" + "---|" * len(cols))
        for r in df.to_dict("records"):
            cells = []
            for c in cols:
                v = r[c]
                if isinstance(v, float):
                    cells.append(
                        ""
                        if math.isnan(v)
                        else f"{v:.0%}"
                        if c.startswith("hit")
                        else f"{v:+.3f}"
                        if c.startswith("edge")
                        else f"{v:+.1f}"
                    )
                else:
                    cells.append(str(v) + (" (few)" if c == "n" and int(v) < MIN_N else ""))
            out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out) + "\n"


async def _load_crypto(
    pairs: list[str], timeframe: str, start: datetime, end: datetime
) -> dict[str, tuple[pd.DataFrame, str, int]]:
    from app.data.sources import BinanceVisionSource
    from app.domain import Timeframe

    src = BinanceVisionSource()
    out = {}
    for pair in pairs:
        df = await src.fetch(pair, Timeframe(timeframe), start, end)
        out[src.market(pair)[1]] = (df, "crypto", 2)
        print(f"{pair}: {len(df)} bars")
    return out


async def _load(
    symbols: list[str], timeframe: str, years: float
) -> tuple[dict[str, tuple[pd.DataFrame, str, int]], datetime, datetime]:
    from app.connectors.mt5 import Mt5Connector, Mt5Settings
    from app.data.frames import bars_to_frame
    from app.domain import Timeframe

    mt5 = Mt5Connector(Mt5Settings())  # read-only: only history is requested
    await mt5.connect()
    tf = Timeframe(timeframe)
    end = datetime.now(UTC)
    start = end - timedelta(days=365 * years)
    specs = {s.symbol: s for s in await mt5.list_symbols()}
    out = {}
    try:
        for want in symbols:
            name = next((n for n in specs if n.upper().replace(".", "").startswith(want.upper())), None)
            if name is None:  # not in Market Watch: look it up by name (the terminal then shows it there)
                try:
                    specs[want] = await mt5.spec(want)
                    name = want
                except Exception:  # any lookup failure means the account does not offer it
                    print(f"{want}: not on this account, skipped")
                    continue
            bars = [b for b in await mt5.get_bars(name, tf, start, end) if b.complete]
            out[name] = (bars_to_frame(bars), specs[name].asset_class.value, specs[name].digits)
            print(f"{name}: {len(bars)} bars")
    finally:
        await mt5.disconnect()
    return out, start, end


def main(argv: Sequence[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--symbols", nargs="*", default=["XAUUSD", "EURUSD", "US30"])
    p.add_argument("--crypto", nargs="*", default=["BTC/USDT"])
    p.add_argument("--timeframe", default="H1")
    p.add_argument("--years", type=float, default=3.0)
    p.add_argument("--out", type=Path, default=Path("../docs/studies/pattern-stats.md"))
    args = p.parse_args(argv)
    data, start, end = asyncio.run(_load(args.symbols, args.timeframe, args.years))
    if args.crypto:
        data |= asyncio.run(_load_crypto(args.crypto, args.timeframe, start, end))
    results = {}
    for name, (df, asset, digits) in data.items():
        results[name] = forward_stats(analyze(df, digits=digits, settings=Settings(asset_class=asset)))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report(results, args.timeframe, start, end), encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
