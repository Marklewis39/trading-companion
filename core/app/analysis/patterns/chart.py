"""Chart patterns on confirmed swings (spec 10, 11, 23-25).

Patterns are reported when they are *confirmed* (a close through the neckline / boundary), never while they form.
Measured-move targets are given with a first target at 0.7 of the move: Bulkowski found the full target is reached
only 60-70% of the time.
"""

from __future__ import annotations

import numpy as np

from app.analysis.features import Detection, fmt
from app.analysis.indicators import functions as fn
from app.analysis.structure.base import Bars

FIRST_TARGET = 0.7


def _first_close(b: Bars, start: int, end: int, level: float, below: bool) -> int | None:
    end = min(end, len(b) - 1)
    if start > end:
        return None
    seg = b.c[start : end + 1]
    idx = np.flatnonzero(seg < level if below else seg > level)
    return int(idx[0]) + start if idx.size else None


def _targets(neck: float, height: float, d: int) -> dict[str, float]:
    return {"target": neck + d * height, "first_target": neck + d * FIRST_TARGET * height, "height": height}


# ---------------------------------------------------------------- double top / bottom


def doubles(
    b: Bars, sw: list[Detection], tol_atr: float = 0.5, min_sep: int = 10, max_sep: int = 120
) -> list[Detection]:
    """Double tops and bottoms. ``meta['termination_rule']`` (V3): the second top reaches the first top's zone
    (highest body to highest wick) without any close above it before the neckline breaks."""
    out: list[Detection] = []
    for kind, d in (("swing_high", -1), ("swing_low", 1)):
        pts = [s for s in sw if s.kind == kind]
        for j in range(1, len(pts)):
            s1, s2 = pts[j - 1], pts[j]
            sep = s2.start - s1.start
            a = b.atr_at(s2.at)
            if not (min_sep <= sep <= max_sep) or abs(s1.price - s2.price) > tol_atr * a:
                continue
            between = slice(s1.start, s2.start + 1)
            neck = float(np.min(b.l[between]) if d < 0 else np.max(b.h[between]))
            conf = _first_close(b, s2.at, s2.at + 2 * sep, neck, below=d < 0)
            if conf is None:
                continue
            if (
                np.any(b.h[s2.at : conf] > max(s1.price, s2.price) + tol_atr * a)
                if d < 0
                else np.any(b.l[s2.at : conf] < min(s1.price, s2.price) - tol_atr * a)
            ):
                continue  # a new extreme first: not this pattern any more
            body_edge = float(
                max(b.o[s1.start], b.c[s1.start]) if d < 0 else min(b.o[s1.start], b.c[s1.start])
            )
            zone = (body_edge, s1.price) if d < 0 else (s1.price, body_edge)
            touches = s2.price >= zone[0] if d < 0 else s2.price <= zone[1]
            closes = b.c[s1.start + 1 : conf]
            no_close = not np.any(closes > zone[1]) if d < 0 else not np.any(closes < zone[0])
            extreme = max(s1.price, s2.price) if d < 0 else min(s1.price, s2.price)
            name = "double_top" if d < 0 else "double_bottom"
            word = "Double top" if d < 0 else "Double bottom"
            t = _targets(neck, abs(extreme - neck), d)
            out.append(Detection(name, d, conf, s1.start, neck,
                                 f"{word} at {fmt(extreme, b.digits)} confirmed by a close {'below' if d < 0 else 'above'} "
                                 f"{fmt(neck, b.digits)}; first target {fmt(t['first_target'], b.digits)}",
                                 meta={**t, "neckline": neck, "retest": neck, "termination_rule": bool(touches and no_close),
                                       "zone": zone}))  # fmt: skip
    return out


# ---------------------------------------------------------------- head and shoulders


def head_shoulders(
    b: Bars, sw: list[Detection], shoulder_atr: float = 1.0, max_wait: int = 60
) -> list[Detection]:
    out: list[Detection] = []
    for kind, other, d in (("swing_high", "swing_low", -1), ("swing_low", "swing_high", 1)):
        pts = [s for s in sw if s.kind == kind]
        lows = [s for s in sw if s.kind == other]
        for j in range(2, len(pts)):
            ls, hd, rs = pts[j - 2], pts[j - 1], pts[j]
            a = b.atr_at(rs.at)
            head_ok = (
                (hd.price > ls.price and hd.price > rs.price)
                if d < 0
                else (hd.price < ls.price and hd.price < rs.price)
            )
            if not head_ok or abs(ls.price - rs.price) > shoulder_atr * a:
                continue
            n1 = [x for x in lows if ls.start < x.start < hd.start]
            n2 = [x for x in lows if hd.start < x.start < rs.start]
            if not n1 or not n2:
                continue
            p1, p2 = n1[-1], n2[-1]
            slope = (p2.price - p1.price) / (p2.start - p1.start)
            conf = None
            for t in range(rs.at, min(rs.at + max_wait, len(b) - 1) + 1):
                neck = p2.price + slope * (t - p2.start)
                if (b.c[t] < neck) if d < 0 else (b.c[t] > neck):
                    conf = t
                    break
            if conf is None:
                continue
            neck_at = p2.price + slope * (conf - p2.start)
            height = abs(hd.price - (p1.price + slope * (hd.start - p1.start)))
            name = "head_shoulders" if d < 0 else "inverse_head_shoulders"
            word = "Head and shoulders" if d < 0 else "Inverse head and shoulders"
            t2 = _targets(neck_at, height, d)
            out.append(Detection(name, d, conf, ls.start, neck_at,
                                 f"{word} (head {fmt(hd.price, b.digits)}) confirmed through the neckline at "
                                 f"{fmt(neck_at, b.digits)}; first target {fmt(t2['first_target'], b.digits)}",
                                 meta={**t2, "neckline": neck_at, "neck_slope": slope, "retest": neck_at}))  # fmt: skip
    return out


# ---------------------------------------------------------------- triangles, wedges, rectangles


def _line(pts: list[Detection]) -> tuple[float, float]:
    x = np.array([p.start for p in pts], dtype=float)
    y = np.array([p.price for p in pts], dtype=float)
    slope, icept = np.polyfit(x, y, 1)
    return float(slope), float(icept)


def converging(
    b: Bars, sw: list[Detection], n: int = 3, flat: float = 0.02, max_wait: int = 40
) -> list[Detection]:
    """Triangles, wedges and rectangles from regression lines through the last ``n`` swing highs and lows (slopes in
    ATR per bar). Reported at the breakout: the first close beyond either line; the retest reference is the line."""
    out: list[Detection] = []
    highs = [s for s in sw if s.kind == "swing_high"]
    lows = [s for s in sw if s.kind == "swing_low"]
    seen: set[tuple[tuple[int, ...], tuple[int, ...]]] = (
        set()
    )  # swing windows already tried (data-defined only)
    for s in sw:
        hs = [x for x in highs if x.at <= s.at][-n:]
        ls = [x for x in lows if x.at <= s.at][-n:]
        if len(hs) < n or len(ls) < n:
            continue
        key = (tuple(x.start for x in hs), tuple(x.start for x in ls))
        if key in seen:
            continue
        seen.add(key)  # before the breakout search: a breakout not seen yet must not change later choices
        a = b.atr_at(s.at)
        if a <= 0:
            continue
        sh, ih = _line(hs)
        sl, il = _line(ls)
        nh, nl = sh / a, sl / a
        start = min(hs[0].start, ls[0].start)
        width_now = (sh * s.at + ih) - (sl * s.at + il)
        if width_now <= 0:
            continue
        if abs(nh) <= flat and abs(nl) <= flat:
            kind, label, d = "rectangle", "Rectangle", 0
        elif abs(nh) <= flat and nl > flat:
            kind, label, d = "triangle", "Ascending triangle", 1
        elif nh < -flat and abs(nl) <= flat:
            kind, label, d = "triangle", "Descending triangle", -1
        elif nh < -flat and nl > flat:
            kind, label, d = "triangle", "Symmetrical triangle", 0
        elif nh > flat and nl > flat and nl > nh:
            kind, label, d = "wedge", "Rising wedge", -1
        elif nh < -flat and nl < -flat and nh < nl:
            kind, label, d = "wedge", "Falling wedge", 1
        else:
            continue
        brk = None
        for t in range(s.at + 1, min(s.at + max_wait, len(b) - 1) + 1):
            up_line, dn_line = sh * t + ih, sl * t + il
            if b.c[t] > up_line:
                brk = (t, 1, up_line)
                break
            if b.c[t] < dn_line:
                brk = (t, -1, dn_line)
                break
        if brk is None:
            continue
        t, bd, level = brk
        height = float(max(x.price for x in hs) - min(x.price for x in ls))
        tg = _targets(level, height, bd)
        out.append(Detection(kind, bd, t, start, level,
                             f"{label} broke {'up' if bd > 0 else 'down'} at {fmt(level, b.digits)}"
                             f"{'' if d in (0, bd) else ' (against its usual direction)'}; retest level {fmt(level, b.digits)}",
                             meta={**tg, "pattern": label, "upper": (sh, ih), "lower": (sl, il), "retest": level,
                                   "usual_direction": d}))  # fmt: skip
    first: dict[tuple[str, int], Detection] = {}
    for x in out:  # overlapping swing windows can find the same breakout: keep the first
        first.setdefault((x.kind, x.at), x)
    return sorted(first.values(), key=lambda x: x.at)


# ---------------------------------------------------------------- flags


def flags(
    b: Bars, pole_atr: float = 3.0, pole_max: int = 10, flag_min: int = 3, flag_max: int = 20
) -> list[Detection]:
    """A pole (move of at least ``pole_atr`` x ATR within ``pole_max`` bars), a tight pullback retracing at most half
    of it, then a close beyond the pullback's extreme. Target: the pole's height added to the breakout."""
    out: list[Detection] = []
    n = len(b)
    last_end = -1
    for t in range(pole_max + flag_min, n):
        a = b.atr_at(t)
        if a <= 0 or t <= last_end:
            continue
        for d in (1, -1):
            for f in range(flag_min, flag_max + 1):
                pole_end = t - f  # last bar of the pole
                if pole_end - pole_max < 0:
                    break
                flag = slice(pole_end + 1, t)
                if pole_end + 1 >= t:
                    continue
                if d > 0:
                    pole_top = float(b.h[pole_end])
                    pole_low = float(np.min(b.l[pole_end - pole_max : pole_end + 1]))
                    height = pole_top - pole_low
                    if (
                        height < pole_atr * a
                        or float(np.max(b.h[pole_end - pole_max : pole_end + 1])) > pole_top
                    ):
                        continue
                    flag_hi, flag_lo = float(np.max(b.h[flag])), float(np.min(b.l[flag]))
                    if flag_hi > pole_top or pole_top - flag_lo > 0.5 * height or b.c[t] <= flag_hi:
                        continue
                    level = flag_hi
                else:
                    pole_bot = float(b.l[pole_end])
                    pole_high = float(np.max(b.h[pole_end - pole_max : pole_end + 1]))
                    height = pole_high - pole_bot
                    if (
                        height < pole_atr * a
                        or float(np.min(b.l[pole_end - pole_max : pole_end + 1])) < pole_bot
                    ):
                        continue
                    flag_hi, flag_lo = float(np.max(b.h[flag])), float(np.min(b.l[flag]))
                    if flag_lo < pole_bot or flag_hi - pole_bot > 0.5 * height or b.c[t] >= flag_lo:
                        continue
                    level = flag_lo
                if np.any(b.c[pole_end + 1 : t] > level) if d > 0 else np.any(b.c[pole_end + 1 : t] < level):
                    continue  # already broke out earlier
                tg = {
                    "target": level + d * height,
                    "first_target": level + d * FIRST_TARGET * height,
                    "height": height,
                }
                out.append(Detection("flag", d, t, pole_end - pole_max, level,
                                     f"{'Bull' if d > 0 else 'Bear'} flag: a sharp {'rise' if d > 0 else 'fall'} of "
                                     f"{height / a:.1f} x ATR, a pause, then a break of {fmt(level, b.digits)}",
                                     meta={**tg, "retest": level, "flag_bars": f}))  # fmt: skip
                last_end = t
                break
            if last_end == t:
                break
    return out


# ---------------------------------------------------------------- Wyckoff spring / upthrust


def wyckoff(b: Bars, window: int = 40, vol_n: int = 20) -> list[Detection]:
    out: list[Detection] = []
    vol_avg = fn.sma(np.nan_to_num(b.v, nan=0.0), vol_n)
    for t in range(window, len(b)):
        lo_r, hi_r = float(np.min(b.l[t - window : t])), float(np.max(b.h[t - window : t]))
        if not (np.isfinite(vol_avg[t - 1]) and vol_avg[t - 1] > 0 and b.v[t] > vol_avg[t - 1]):
            continue
        if b.l[t] < lo_r < b.c[t]:
            out.append(Detection("spring", 1, t, t, lo_r,
                                 f"Spring: dipped below the range low {fmt(lo_r, b.digits)} and closed back inside on high volume"))  # fmt: skip
        elif b.h[t] > hi_r > b.c[t]:
            out.append(Detection("upthrust", -1, t, t, hi_r,
                                 f"Upthrust: pushed above the range high {fmt(hi_r, b.digits)} and closed back inside on high volume"))  # fmt: skip
    return out


# ---------------------------------------------------------------- RSI divergence


def rsi_divergence(b: Bars, sw: list[Detection], n: int = 14, max_sep: int = 60) -> list[Detection]:
    """Price higher high + RSI lower high (bearish), or the mirror. ``meta['at_level']`` says whether the second
    swing is within 0.5 x ATR of an earlier swing of the same type: only use it with that S/R context."""
    r = fn.rsi(b.c, n)
    out: list[Detection] = []
    for kind, d in (("swing_high", -1), ("swing_low", 1)):
        pts = [s for s in sw if s.kind == kind]
        for j in range(1, len(pts)):
            s1, s2 = pts[j - 1], pts[j]
            if s2.start - s1.start > max_sep:
                continue
            r1, r2 = r[s1.start], r[s2.start]
            if not (np.isfinite(r1) and np.isfinite(r2)):
                continue
            if d < 0 and not (s2.price > s1.price and r2 < r1):
                continue
            if d > 0 and not (s2.price < s1.price and r2 > r1):
                continue
            a = b.atr_at(s2.at)
            at_level = any(abs(p.price - s2.price) <= 0.5 * a for p in pts[: j - 1])
            out.append(Detection("rsi_divergence", d, s2.at, s1.start, s2.price,
                                 f"{'Bearish' if d < 0 else 'Bullish'} RSI divergence: price made a "
                                 f"{'higher high' if d < 0 else 'lower low'} ({fmt(s2.price, b.digits)}) but RSI did not"
                                 + (" - at an earlier level" if at_level else ""),
                                 meta={"rsi": (float(r1), float(r2)), "at_level": at_level}))  # fmt: skip
    return out
