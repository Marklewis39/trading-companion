"""Backtest from the command line (T13).

    python -m app.lab.backtest --strategy s1 --symbols XAUUSD,EURUSD --tf D1 --from 2015 --to 2025
    python -m app.lab.backtest --strategy s3 --crypto BTC/USDT --tf H4 --from 2021
    python -m app.lab.backtest --strategy s1 --symbols XAUUSD,EURUSD,US30 --from 2012 --validate   (T14)

MT5 symbols come from the running terminal (read-only: only history and contract specs are asked for). Crypto
uses Binance's public bulk files. Reports go to ``reports/backtests`` (HTML and JSON). Every run is logged as a
trial in the app's lab registry (``~/.trading-companion/lab.db``); the validation lab counts them.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from app.domain import AssetClass, SymbolSpec, Timeframe, TradingHours
from app.lab.backtest.engine import BacktestConfig, Market
from app.lab.backtest.fx import fetch_rates
from app.lab.backtest.suite import backtest
from app.lab.costs import CostSettings
from app.lab.report import save
from app.strategies import REGISTRY, Strategy


def find_strategy(name: str) -> type[Strategy]:
    key = name.lower()
    for sid, cls in REGISTRY.items():
        if sid == key or sid.split("_")[0] == key:
            return cls
    raise SystemExit(f"unknown strategy {name!r}; choose one of: {', '.join(REGISTRY)}")


def crypto_spec(pair: str, taker_fee: Decimal = Decimal("0.001")) -> SymbolSpec:
    """Binance spot defaults (0.1% taker fee); good enough for history where the exchange is not connected."""
    base, quote = pair.split("/")
    return SymbolSpec(symbol=pair, asset_class=AssetClass.CRYPTO_SPOT, base=base, quote=quote, tick_value_ccy=quote,
                      digits=2, tick_size=Decimal("0.01"), tick_value=Decimal("0.01"), contract_size=Decimal(1),
                      lot_min=Decimal("0.00001"), lot_max=Decimal(9000), lot_step=Decimal("0.00001"),
                      margin_rate=Decimal(1), trading_hours=TradingHours.ALWAYS, taker_fee=taker_fee)  # fmt: skip


async def load(
    symbols: list[str], crypto: list[str], tf: Timeframe, start: datetime, end: datetime
) -> list[Market]:
    out: list[Market] = []
    if symbols:
        from app.connectors.mt5 import Mt5Connector, Mt5Settings
        from app.data.frames import bars_to_frame

        mt5 = Mt5Connector(Mt5Settings())  # read-only: history and specs only
        await mt5.connect()
        try:
            names = {s.symbol: s for s in await mt5.list_symbols()}
            for want in symbols:
                name = next((n for n in names if n.upper().replace(".", "").startswith(want.upper())), want)
                try:
                    spec = names.get(name) or await mt5.spec(name)
                except Exception:  # the account does not offer it
                    print(f"{want}: not on this account, skipped")
                    continue
                bars = [b for b in await mt5.get_bars(spec.symbol, tf, start, end) if b.complete]
                print(f"{spec.symbol}: {len(bars)} bars")
                df = bars_to_frame(bars)
                df.attrs["instrument"] = spec.symbol
                out.append(Market(spec, df))
            try:
                out = await fetch_rates(
                    out, list(names.values()), lambda s: mt5.get_bars(s, tf, start, end), tf, "USD"
                )
            except ValueError as e:
                raise SystemExit(str(e)) from e
        finally:
            await mt5.disconnect()
    if crypto:
        from app.data.sources import BinanceVisionSource

        src = BinanceVisionSource()
        for pair in crypto:
            df = await src.fetch(pair, tf, start, end)
            print(f"{pair}: {len(df)} bars")
            df.attrs["instrument"] = pair
            out.append(Market(crypto_spec(pair), df))
    return out


def main(argv: Sequence[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--strategy", required=True, help="e.g. s1, s3_ma_pullback")
    p.add_argument("--symbols", default="", help="MT5 symbols, comma-separated")
    p.add_argument("--crypto", default="", help="Binance pairs, comma-separated, e.g. BTC/USDT")
    p.add_argument("--tf", default="D1")
    p.add_argument("--from", dest="start", default="2015")
    p.add_argument("--to", dest="end", default=None)
    p.add_argument(
        "--warmup-years", type=float, default=1.0, help="history loaded before --from for indicators"
    )
    p.add_argument("--balance", type=Decimal, default=Decimal(10_000))
    p.add_argument(
        "--commission", type=Decimal, default=Decimal(0), help="per lot per side (raw-spread accounts)"
    )
    p.add_argument("--no-costs", action="store_true", help="the 'before costs' run (never trade on this)")
    p.add_argument("--seeds", type=int, default=100)
    p.add_argument("--out", type=Path, default=Path("../reports/backtests"))
    p.add_argument(
        "--validate", action="store_true", help="run the T14 validation lab (walk-forward, approval)"
    )
    p.add_argument("--no-related", action="store_true", help="validation: skip the related-market check")
    a = p.parse_args(argv)
    tf = Timeframe(a.tf)
    trade_from = datetime.fromisoformat(a.start if "-" in a.start else f"{a.start}-01-01").replace(tzinfo=UTC)
    end = (datetime.fromisoformat(a.end if "-" in a.end else f"{a.end}-12-31").replace(tzinfo=UTC)
           if a.end else datetime.now(UTC))  # fmt: skip
    load_from = trade_from.replace(year=trade_from.year - max(int(a.warmup_years), 1))
    markets = asyncio.run(load([s for s in a.symbols.split(",") if s], [c for c in a.crypto.split(",") if c],
                               tf, load_from, end))  # fmt: skip
    if not markets:
        raise SystemExit("no data loaded")
    cfg = BacktestConfig(tf, start_balance=a.balance, trade_from=trade_from,
                         costs=CostSettings(enabled=not a.no_costs, commission_per_lot_side=a.commission))  # fmt: skip
    if a.validate:
        _validate(a, markets, cfg, tf, load_from, end)
        return
    _, doc = backtest(find_strategy(a.strategy)(), markets, cfg, seeds=a.seeds)  # logs a trial in lab.db
    j, h = save(doc, a.out)
    print(doc["verdict"]["text"])
    print(f"wrote {h}\n      {j}")


def _validate(a: argparse.Namespace, markets: list[Market], cfg: BacktestConfig, tf: Timeframe,
              load_from: datetime, end: datetime) -> None:  # fmt: skip
    """The validation lab writes every configuration it tries to the app's registry (no switch to skip it)."""
    from app.config import default_data_dir
    from app.journal.trades import TradeJournal
    from app.lab import validation as v
    from app.lab.registry import LabRegistry
    from app.strategies.status import StatusStore

    strategy = find_strategy(a.strategy)()
    related: list[Market] = []
    if not a.no_related:
        names = v.related_symbols([m.spec.canonical for m in markets])
        mt5 = [s for s in names if "/" not in s] if a.symbols else []
        cx = [s for s in names if "/" in s]
        related = asyncio.run(load(mt5, cx, tf, load_from, end)) if (mt5 or cx) else []
    home = default_data_dir()
    paper: list[v.PaperTrade] = []
    if (home / "state.db").exists():
        journal = TradeJournal(home / "state.db")
        symbols = {m.spec.canonical for m in markets}
        from app.domain.symbols import canonical_symbol

        paper = [v.PaperTrade(t.closed_at, float(t.net), float(t.planned_risk) if t.planned_risk else None)
                 for t in journal.trades() if t.strategy == strategy.id and t.tags.get("venue") == "paper"
                 and canonical_symbol(t.symbol) in symbols]  # fmt: skip
    registry = LabRegistry.default()
    status = StatusStore(home / "strategy_status.json", managed=REGISTRY)
    try:
        doc = v.validate(strategy, markets, cfg, registry=registry, related=related, paper=paper, status=status,
                         settings=v.ValidationSettings(seeds=a.seeds))  # fmt: skip
    finally:
        registry.close()
    j, h = v.save(doc, a.out)
    print(doc["verdict"]["text"])
    for i in doc["items"]:
        print(f"  {i['n']:>2} {i['level']:<5} {i['title']}: {i['text']}")
    print(f"wrote {h}\n      {j}")


if __name__ == "__main__":
    main()
