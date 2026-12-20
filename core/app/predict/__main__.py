"""Prediction layer from the command line (T27).

    python -m app.predict check --symbols EURUSD,XAUUSD --crypto BTC/USDT --tf D1 --from 2012
    python -m app.predict train --strategy s1 --symbols XAUUSD,EURUSD,US30 --tfs D1,H4 --from 2012

``check``: per market, the chosen volatility model against the 20-bar baseline (QLIKE, out of sample) and the
realised coverage of the conformal 80% ranges for 1, 5 and 20 bars. ``train``: fit and judge the meta-label
model; it is saved to the app's data folder and logged as a trial in the lab registry. MT5 is read-only.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime

from app.domain import Timeframe
from app.lab.backtest.__main__ import find_strategy, load


def main(argv: Sequence[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=("check", "train"))
    p.add_argument("--strategy", default="")
    p.add_argument("--symbols", default="")
    p.add_argument("--crypto", default="")
    p.add_argument("--tf", default="D1")
    p.add_argument("--tfs", default="D1")
    p.add_argument("--from", dest="start", default="2012")
    a = p.parse_args(argv)
    start = datetime.fromisoformat(a.start if "-" in a.start else f"{a.start}-01-01").replace(tzinfo=UTC)
    end = datetime.now(UTC)
    symbols = [s for s in a.symbols.split(",") if s]
    crypto = [c for c in a.crypto.split(",") if c]
    if a.command == "check":
        from app.predict.ranges import price_range
        from app.predict.volatility import forecast

        for m in asyncio.run(load(symbols, crypto, Timeframe(a.tf), start, end)):
            if len(m.df) < 500:
                print(f"{m.symbol}: too little history")
                continue
            vf = forecast(m.df)
            cov = []
            for h in (1, 5, 20):
                r = price_range(m.df, horizon=h, level=0.8, vol=vf)
                cov.append(f"{h}-bar {r.coverage:.1%}" if r.coverage is not None else f"{h}-bar n/a")
            print(f"{m.symbol}: volatility model {vf.model} (QLIKE {vf.qlike[vf.model]:.4f} vs 20-bar "
                  f"{vf.baseline_qlike:.4f}, beats baseline: {vf.beats_baseline}); 80% ranges covered "
                  + ", ".join(cov))  # fmt: skip
        return
    from app.config import default_data_dir
    from app.lab.registry import LabRegistry
    from app.predict.metalabel import train
    from app.predict.service import ModelStore, dataset

    strategy = find_strategy(a.strategy)()
    pairs = []
    for tf in [Timeframe(t) for t in a.tfs.split(",") if t]:
        pairs += [(m, tf) for m in asyncio.run(load(symbols, crypto, tf, start, end))]
    events, X = dataset(strategy, pairs)
    registry = LabRegistry.default()
    try:
        model = train(events, X, registry=registry, strategy=strategy.id)
    finally:
        registry.close()
    path = ModelStore(default_data_dir() / "models").save(model)
    print(
        f"{len(events)} labelled ideas, win rate {model.wins / max(model.n, 1):.1%}, breakeven {model.breakeven:.1%}"
    )
    print(model.reason)
    for k, v in model.report.items():
        if k != "reliability":
            print(f"  {k}: {v}")
    print(f"saved {path}")


if __name__ == "__main__":
    main()
