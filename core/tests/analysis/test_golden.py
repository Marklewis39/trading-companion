"""Golden tests: our values against indicator values exported from TradingView.

Put exports in ``tests/analysis/golden/`` (how: docs/indicators/GOLDEN.md). Each CSV is a TradingView
"Export chart data" file with built-in indicators on DEFAULT settings. Recognised columns are compared after
the warm-up period with 1e-6 relative tolerance; unknown columns are ignored.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from app.analysis.indicators import CATALOG
from app.analysis.indicators import functions as fn

GOLDEN = Path(__file__).parent / "golden"
FILES = sorted(GOLDEN.glob("*.csv")) if GOLDEN.exists() else []

Series = Callable[[pd.DataFrame], Any]


def _cols(df: pd.DataFrame) -> tuple[Any, Any, Any]:
    return df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()


# TradingView column title → (our computation, warm-up bars)
TV_COLUMNS: dict[str, tuple[Series, int]] = {
    "RSI": (lambda d: fn.rsi(d["close"], 14), CATALOG["rsi"].warmup_bars()),
    "ATR": (lambda d: fn.atr(*_cols(d), 14), CATALOG["atr"].warmup_bars()),
    "ADX": (lambda d: fn.dmi(*_cols(d))["adx"], 150),
    "+DI": (lambda d: fn.dmi(*_cols(d))["plus_di"], 150),
    "-DI": (lambda d: fn.dmi(*_cols(d))["minus_di"], 150),
    "MACD": (lambda d: fn.macd(d["close"])["macd"], 120),
    "Signal": (lambda d: fn.macd(d["close"])["signal"], 130),
    "Histogram": (lambda d: fn.macd(d["close"])["hist"], 130),
    "Basis": (lambda d: fn.bollinger(d["close"])["mid"], 20),
    "Upper": (lambda d: fn.bollinger(d["close"])["upper"], 20),
    "Lower": (lambda d: fn.bollinger(d["close"])["lower"], 20),
    "%K": (lambda d: fn.stochastic(*_cols(d))["k"], 20),
    "%D": (lambda d: fn.stochastic(*_cols(d))["d"], 20),
    "ParabolicSAR": (lambda d: fn.psar(*_cols(d)), 50),
    "OnBalanceVolume": (lambda d: fn.obv(d["close"], d["Volume"]) if "Volume" in d else None, 1),
}


@pytest.mark.skipif(
    not FILES, reason="no TradingView exports in tests/analysis/golden (see docs/indicators/GOLDEN.md)"
)
@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_matches_tradingview_export(path: Path) -> None:
    df = pd.read_csv(path)
    checked = 0
    for col, (ours, warm) in TV_COLUMNS.items():
        if col not in df:
            continue
        mine = ours(df)
        if mine is None:
            continue
        theirs = df[col].to_numpy(dtype=float)
        a, b = np.asarray(mine, dtype=float)[warm:], theirs[warm:]
        ok = ~np.isnan(a) & ~np.isnan(b)
        assert ok.sum() > 0, col
        np.testing.assert_allclose(a[ok], b[ok], rtol=1e-6, atol=1e-9, err_msg=f"{path.name}: {col}")
        checked += 1
    assert checked, f"{path.name}: no recognised indicator columns"
