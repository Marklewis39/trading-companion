# T09 — Indicator library

**Phase:** 1 · **Depends on:** T07 · **Effort:** 4–5 days

## Goal
A fast, exact, well-tested indicator library whose values **match TradingView/MT5/StockCharts** conventions,
with incremental (streaming) updates for live trading.

## Specifications (defaults; all parameters configurable)
| Indicator | Formula notes | Defaults |
|-----------|---------------|----------|
| SMA / EMA | EMA α = 2/(N+1), seeded with SMA of first N | 20, 50, 200 |
| **Wilder smoothing** | `S_t = (S_{t-1}·(N−1) + x_t)/N` (α = 1/N) — used by RSI, ATR, ADX/DMI | N=14 |
| RSI | Wilder avg gain / avg loss | 14; 70/30; RSI(2) at 10/90 for Connors-style |
| MACD | EMA12 − EMA26; signal EMA9; histogram. Use PPO (% version) to compare across assets | 12/26/9 |
| Bollinger | SMA20 ± k·σ (population σ); %B, BandWidth | 20, 2.0 |
| ATR | Wilder avg of True Range = max(H−L, |H−Cprev|, |L−Cprev|) | 14 |
| ADX / +DI / −DI | Wilder DM/TR smoothing; DX = 100·|+DI−−DI|/(+DI+−DI); ADX = Wilder(DX) | 14; >25 trend, <20 no trend |
| Stochastic | %K = 100·(C−LL)/(HH−LL); slow/full variants | 14/3/3; 80/20 |
| Donchian | Highest high / lowest low of previous N bars, **excluding current bar** | 20, 55 |
| Keltner | EMA20 ± 2·ATR(10) | |
| Ichimoku | Tenkan 9, Kijun 26, Senkou B 52, displacement 26 (no future-shifted values used in signals!) | |
| Parabolic SAR | AF 0.02 step 0.02 max 0.20; SAR may not enter prior 2 bars' range | |
| VWAP | Σ(typical price × volume)/Σ volume, reset each session; anchored VWAP variant | session |
| OBV | cumulative ±volume by close direction (only slope matters) | |
| Pivot points | Standard, Fibonacci, Camarilla, DeMark; period by chart timeframe (intraday ≤15m → prior day; 30–120m → prior week; daily → prior month) | |
| Fibonacci | 23.6, 38.2, 50, 61.8, 78.6 retracements; 127.2, 161.8 extensions; on confirmed swings only | |
| Realised volatility | stdev of log returns, annualised by asset's bars/year | 20 |
| Percentile rank | rolling percentile of any series (e.g. ATR percentile for regime) | 252 |

## Steps
1. `analysis/indicators/` — pure numpy/numba functions `f(arrays, params) -> arrays` + incremental classes with `update(bar)`.
2. **Warm-up metadata**: each indicator declares `warmup_bars` (RSI/ATR/ADX: ≥ 10×N recommended, ADX ~150); values
   during warm-up are `NaN` and strategies may not use them.
3. **Golden tests**: compare against reference values exported from TradingView/MT5 for EURUSD H1, XAUUSD H1, BTCUSDT H4
   (store CSV fixtures). Tolerance 1e-6 relative after warm-up.
4. **Batch == streaming** property test: computing over a full array equals feeding bars one by one.
5. Tick-volume indicators (VWAP, OBV, volume profile) flagged `volume_quality="tick"` on FX/CFD symbols; UI labels them "approximate".
6. Indicator catalog metadata (name, category trend/momentum/volatility/volume, plain-English explanation) for the UI's "What does this mean?" panels.

## Acceptance criteria
- [ ] Golden tests pass for every indicator in the table.
- [ ] Batch/stream equality property tests pass.
- [ ] 1M bars × 20 indicators computes in < 2 s on a laptop (numba).
- [ ] Every indicator has a beginner explanation string.

## Pitfalls
- Using EMA where Wilder smoothing is expected gives values that won't match any platform.
- Ichimoku's forward-shifted cloud is *display only*; signals must use values known at bar close.
- Redundancy: RSI, Stochastic and Williams %R carry similar information — the strategy layer should not count them as independent confirmations.

## References
- Knowledge base: Chart fundamentals & indicators.

## Status (v1 build)
Code: `core/app/analysis/indicators/` — `functions.py` (batch), `streaming.py` (live `update`), `catalog.py`
(warm-up, category, beginner explanation, oscillator family), `_kernels.py` (numba-compiled loops; plain
Python without numba), `compute()` and `prior_period_pivots()` in `__init__.py`.

- [ ] Golden tests against TradingView/MT5 exports: test and instructions ready (`docs/indicators/GOLDEN.md`),
      no exports yet. Meanwhile every indicator is checked against naive reference formulas, and RSI against
      Wilder's worked example (converges as expected; the worksheet's seed is rounded).
- [x] Batch = streaming property tests (13 live indicators).
- [x] 1M bars × 20 indicators < 2 s with numba.
- [x] Every indicator has a beginner explanation.
- [x] No-lookahead: adding new bars never changes earlier values (all catalog indicators).
