# Golden indicator tests: checking our numbers against TradingView

The indicator library follows TradingView's formulas (Wilder smoothing for RSI/ATR/ADX, EMA seeded with an
SMA, population standard deviation for Bollinger Bands, `ta.sar` for Parabolic SAR). These tests confirm it
on real charts.

## Export a chart (free TradingView account is enough)
1. Open the chart, e.g. `OANDA:EURUSD` 1h, `OANDA:XAUUSD` 1h, `BINANCE:BTCUSDT` 4h.
2. Add the built-in indicators with **default settings**: RSI, ATR, DMI (gives ADX, +DI, -DI), MACD,
   Bollinger Bands, Stochastic, Parabolic SAR, On Balance Volume.
3. Scroll back so at least ~1,000 bars are loaded.
4. Chart menu (top left) → **Export chart data…** → time format ISO → Export.
5. Save the file as `core/tests/analysis/golden/<symbol>_<timeframe>.csv` (e.g. `EURUSD_H1.csv`).

Rename the price columns if needed so they are `open, high, low, close` (TradingView uses these names).

## Run
```powershell
cd core; python -m pytest tests/analysis/test_golden.py -v
```
Each recognised column is compared after its warm-up period with 1e-6 relative tolerance. Without files
the test is skipped.

MT5 comparison comes with the MQL5 overlay (T29): an export script there writes the same CSV layout from
MT5's own indicators.
