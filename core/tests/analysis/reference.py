"""Deliberately naive reference implementations, written straight from the published formulas (and from
TradingView's Pine reference code for ta.rma / ta.rsi / ta.atr / ta.dmi). Slow but easy to check by eye."""

from __future__ import annotations

import math
import statistics

NAN = float("nan")


def sma(x: list[float], n: int) -> list[float]:
    return [NAN if i < n - 1 else sum(x[i - n + 1 : i + 1]) / n for i in range(len(x))]


def smoothed(x: list[float], n: int, alpha: float) -> list[float]:
    """Pine: sum := na(sum[1]) ? ta.sma(src, length) : alpha * src + (1 - alpha) * nz(sum[1])"""
    out, prev, seen = [], NAN, []
    for v in x:
        if math.isnan(v):
            out.append(prev)
            continue
        if math.isnan(prev):
            seen.append(v)
            if len(seen) == n:
                prev = sum(seen) / n
        else:
            prev = alpha * v + (1 - alpha) * prev
        out.append(prev)
    return out


def ema(x: list[float], n: int) -> list[float]:
    return smoothed(x, n, 2 / (n + 1))


def rma(x: list[float], n: int) -> list[float]:
    return smoothed(x, n, 1 / n)


def rsi(c: list[float], n: int) -> list[float]:
    ch = [NAN] + [c[i] - c[i - 1] for i in range(1, len(c))]
    up = rma([NAN if math.isnan(d) else max(d, 0.0) for d in ch], n)
    dn = rma([NAN if math.isnan(d) else max(-d, 0.0) for d in ch], n)
    out = []
    for u, d in zip(up, dn, strict=True):
        if math.isnan(u):
            out.append(NAN)
        elif d == 0:
            out.append(100.0 if u > 0 else 50.0)
        else:
            out.append(100 - 100 / (1 + u / d))
    return out


def tr(h: list[float], lo: list[float], c: list[float]) -> list[float]:
    return [h[0] - lo[0]] + [
        max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])) for i in range(1, len(h))
    ]


def atr(h: list[float], lo: list[float], c: list[float], n: int) -> list[float]:
    return rma(tr(h, lo, c), n)


def dmi(
    h: list[float], lo: list[float], c: list[float], n: int, m: int
) -> tuple[list[float], list[float], list[float]]:
    size = len(h)
    pdm, mdm, t = [NAN], [NAN], [NAN]
    for i in range(1, size):
        up, down = h[i] - h[i - 1], lo[i - 1] - lo[i]
        pdm.append(up if up > down and up > 0 else 0.0)
        mdm.append(down if down > up and down > 0 else 0.0)
        t.append(max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])))
    trs, ps, ms = rma(t, n), rma(pdm, n), rma(mdm, n)
    plus = [100 * p / s if not math.isnan(s) else NAN for p, s in zip(ps, trs, strict=True)]
    minus = [100 * q / s if not math.isnan(s) else NAN for q, s in zip(ms, trs, strict=True)]
    dx = [100 * abs(p - q) / ((p + q) or 1.0) for p, q in zip(plus, minus, strict=True)]
    return plus, minus, rma(dx, m)


def bollinger(c: list[float], n: int, k: float) -> tuple[list[float], list[float]]:
    up, lo = [], []
    for i in range(len(c)):
        if i < n - 1:
            up.append(NAN)
            lo.append(NAN)
            continue
        w = c[i - n + 1 : i + 1]
        m, sd = statistics.fmean(w), statistics.pstdev(w)
        up.append(m + k * sd)
        lo.append(m - k * sd)
    return up, lo


def stoch_k_raw(h: list[float], lo: list[float], c: list[float], n: int) -> list[float]:
    out = []
    for i in range(len(c)):
        if i < n - 1:
            out.append(NAN)
            continue
        hh, ll = max(h[i - n + 1 : i + 1]), min(lo[i - n + 1 : i + 1])
        out.append(100 * (c[i] - ll) / (hh - ll) if hh > ll else 50.0)
    return out


def donchian_upper(h: list[float], n: int) -> list[float]:
    return [NAN if i < n else max(h[i - n : i]) for i in range(len(h))]


def obv(c: list[float], v: list[float]) -> list[float]:
    out, total = [0.0], 0.0
    for i in range(1, len(c)):
        total += v[i] if c[i] > c[i - 1] else -v[i] if c[i] < c[i - 1] else 0.0
        out.append(total)
    return out
