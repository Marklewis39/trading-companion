# Regime evaluation (T11)

Generated 2026-12-15, H1 bars, 2023-12-16 to 2026-12-15. For the label known at a bar, what the next 20 bars did (windows don't overlap). Thresholds were fixed before looking at this data (not tuned on it), so this is out-of-sample.

- `fwd_eff`: net move / path length over the next bars (higher = cleaner directional move). Trend labels should beat range labels.
- `with_trend`: move in the labelled trend's direction, in ATR units, and how often it went that way.
- `fwd_vol`: average bar range over the next bars / the market's median bar range. It should rise from low to extreme.

These describe the past on these markets only; T14 walk-forward is where thresholds may be tuned.

## XAUUSD

| regime | n | share | fwd_eff | ± | with_trend (ATR) | ± | hit |
|---|---|---|---|---|---|---|---|
| all | 861 | 100% | 0.249 | 0.006 |  |  |  |
| trend_up | 189 | 22% | 0.244 | 0.013 | +0.44 | 0.24 | 54% |
| trend_down | 149 | 17% | 0.215 | 0.014 | +0.07 | 0.22 | 48% |
| range | 214 | 25% | 0.278 | 0.013 |  |  |  |
| unclear | 291 | 34% | 0.244 | 0.010 |  |  |  |
| chaotic | 18 | 2% | 0.325 | 0.038 |  |  |  |

| volatility | n | fwd_vol |
|---|---|---|
| low | 210 | 1.32 |
| normal | 466 | 1.34 |
| high | 120 | 1.49 |
| extreme | 65 | 2.48 |

## EURUSD

| regime | n | share | fwd_eff | ± | with_trend (ATR) | ± | hit |
|---|---|---|---|---|---|---|---|
| all | 913 | 100% | 0.244 | 0.006 |  |  |  |
| trend_up | 160 | 18% | 0.213 | 0.012 | -0.05 | 0.22 | 44% |
| trend_down | 160 | 18% | 0.260 | 0.014 | -0.41 | 0.26 | 46% |
| range | 266 | 29% | 0.258 | 0.011 |  |  |  |
| unclear | 296 | 32% | 0.241 | 0.011 |  |  |  |
| chaotic | 31 | 3% | 0.239 | 0.029 |  |  |  |

| volatility | n | fwd_vol |
|---|---|---|
| low | 214 | 1.24 |
| normal | 522 | 1.21 |
| high | 122 | 1.33 |
| extreme | 55 | 1.60 |

## US30

| regime | n | share | fwd_eff | ± | with_trend (ATR) | ± | hit |
|---|---|---|---|---|---|---|---|
| all | 820 | 100% | 0.283 | 0.008 |  |  |  |
| trend_up | 215 | 26% | 0.295 | 0.015 | +0.05 | 0.46 | 53% |
| trend_down | 149 | 18% | 0.299 | 0.019 | +2.05 | 1.10 | 50% |
| range | 201 | 25% | 0.257 | 0.014 |  |  |  |
| unclear | 225 | 27% | 0.280 | 0.015 |  |  |  |
| chaotic | 30 | 4% | 0.319 | 0.041 |  |  |  |

| volatility | n | fwd_vol |
|---|---|---|
| low | 194 | 1.24 |
| normal | 430 | 1.37 |
| high | 130 | 1.68 |
| extreme | 66 | 1.90 |

## BTCUSDT

| regime | n | share | fwd_eff | ± | with_trend (ATR) | ± | hit |
|---|---|---|---|---|---|---|---|
| all | 1298 | 100% | 0.230 | 0.005 |  |  |  |
| trend_up | 209 | 16% | 0.235 | 0.012 | +0.44 | 0.27 | 51% |
| trend_down | 210 | 16% | 0.203 | 0.011 | +0.10 | 0.20 | 49% |
| range | 391 | 30% | 0.243 | 0.009 |  |  |  |
| unclear | 452 | 35% | 0.232 | 0.008 |  |  |  |
| chaotic | 36 | 3% | 0.213 | 0.023 |  |  |  |

| volatility | n | fwd_vol |
|---|---|---|
| low | 313 | 0.99 |
| normal | 696 | 1.29 |
| high | 190 | 1.58 |
| extreme | 99 | 1.74 |
