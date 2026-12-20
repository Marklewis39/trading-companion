"""Smart Money Concepts features (spec 4-6, 15-19). All are graded "experimental": popular, little independent
evidence. FVGs appear in random data too, and "gaps get filled" happens near the base rate.

Zones keep their later history as bars: ``touched_at`` (price came back into the zone: mitigated) and
``broken_at`` (closed through it: invalidated / filled).
"""

from __future__ import annotations

import numpy as np

from app.analysis.features import Detection, fmt

from .base import Bars


def _first(mask: np.ndarray[tuple[int], np.dtype[np.bool_]], offset: int) -> int | None:
    idx = np.flatnonzero(mask)
    return int(idx[0]) + offset if idx.size else None


def _zone_history(
    b: Bars, after: int, bottom: float, top: float, direction: int
) -> tuple[int | None, int | None]:
    """First bar after ``after`` that trades into the zone, and the first that closes through its far side."""
    if after + 1 >= len(b):
        return None, None
    lo, hi, c = b.l[after + 1 :], b.h[after + 1 :], b.c[after + 1 :]
    if direction > 0:  # demand / bullish gap below price
        return _first(lo <= top, after + 1), _first(c < bottom, after + 1)
    return _first(hi >= bottom, after + 1), _first(c > top, after + 1)


# ---------------------------------------------------------------- fair value gaps


def fvgs(b: Bars, min_atr: float = 0.0) -> list[Detection]:
    """Bullish gap at bar i: low[i] > high[i-2]; bearish: high[i] < low[i-2]. Known at the close of bar i.
    ``min_atr`` drops gaps smaller than that many ATRs (0.25 is a common filter). ``meta['mid']`` is the 50% level."""
    out: list[Detection] = []
    n = len(b)
    if n < 3:
        return out
    bull = np.flatnonzero(b.l[2:] > b.h[:-2]) + 2
    bear = np.flatnonzero(b.h[2:] < b.l[:-2]) + 2
    for i in sorted([*bull.tolist(), *bear.tolist()]):
        up = b.l[i] > b.h[i - 2]
        bottom, top = (float(b.h[i - 2]), float(b.l[i])) if up else (float(b.h[i]), float(b.l[i - 2]))
        a = b.atr_at(i)
        if top - bottom < min_atr * a:
            continue
        d = 1 if up else -1
        touched, broken = _zone_history(b, i, bottom, top, d)
        mid = (top + bottom) / 2
        word = "upward" if up else "downward"
        out.append(Detection("fvg", d, i, i - 2, mid,
                             f"Gap left by a fast {word} move between {fmt(bottom, b.digits)} and {fmt(top, b.digits)} "
                             f"(middle {fmt(mid, b.digits)})",
                             top=top, bottom=bottom, touched_at=touched, broken_at=broken,
                             meta={"mid": mid, "size_atr": round((top - bottom) / a, 3) if a else None}))  # fmt: skip
    return out


# ---------------------------------------------------------------- order blocks


def order_blocks(b: Bars, brk: list[Detection], gaps: list[Detection], sw: list[Detection],
                 rules: frozenset[str] = frozenset({"a", "b", "d"})) -> list[Detection]:  # fmt: skip
    """Order blocks from structure breaks (spec 5, 15, 16).

    For a bullish break at bar t of the swing high made at bar p: the *extreme* block is the last down candle at or
    before the lowest low between p and t (the origin of the move); the *near* block is the last down candle before
    the break, if different. Validator rules (each can be switched off with ``rules``):
    (a) the candle after the block closes above the block's high; (b) the move left a fair value gap; (c) unmitigated
    (read it as of a bar with ``fresh``); (d) it caused a break of structure (always true here).
    Zones: ``range_zone`` = the run of same-colour candles ending at the block, ``pivot_zone`` = the block candle.
    """
    out: list[Detection] = []
    bear_candle = b.c < b.o
    bull_candle = b.c > b.o
    for e in brk:
        t, p, d = e.at, e.start, e.direction
        if t - p < 2:
            continue
        seg = slice(p, t + 1)
        origin = p + int(np.argmin(b.l[seg]) if d > 0 else np.argmax(b.h[seg]))
        opposite = bear_candle if d > 0 else bull_candle
        cands: list[tuple[str, int]] = []
        k = next((i for i in range(origin, max(p - 10, -1), -1) if opposite[i]), None)
        if k is not None:
            cands.append(("extreme", k))
        near = next((i for i in range(t - 1, origin, -1) if opposite[i]), None)
        if near is not None and near != k:
            cands.append(("near", near))
        for where, k in cands:
            rule_a = k + 1 < len(b) and (b.c[k + 1] > b.h[k] if d > 0 else b.c[k + 1] < b.l[k])
            rule_b = any(g.direction == d and k < g.at <= t for g in gaps)
            if ("a" in rules and not rule_a) or ("b" in rules and not rule_b):
                continue
            j = k
            while j - 1 >= 0 and opposite[j - 1] and k - j < 5:
                j -= 1
            rng_bottom, rng_top = float(np.min(b.l[j : k + 1])), float(np.max(b.h[j : k + 1]))
            bottom, top = float(b.l[k]), float(b.h[k])
            touched, broken = _zone_history(b, t, bottom, top, d)
            leg_lo = float(np.min(b.l[seg])) if d > 0 else e.price
            leg_hi = e.price if d > 0 else float(np.max(b.h[seg]))
            pos = ((bottom + top) / 2 - leg_lo) / (leg_hi - leg_lo) if leg_hi > leg_lo else 0.5
            prior = [s for s in sw if s.at <= origin and s.kind == ("swing_low" if d > 0 else "swing_high")]
            swept = bool(prior) and (
                (b.l[origin] < prior[-1].price < b.c[origin])
                if d > 0
                else (b.c[origin] < prior[-1].price < b.h[origin])
            )
            kind_word = "Demand (buyers)" if d > 0 else "Supply (sellers)"
            out.append(Detection("order_block", d, t, k, (bottom + top) / 2,
                                 f"{kind_word} zone {fmt(bottom, b.digits)}-{fmt(top, b.digits)}: the last "
                                 f"{'down' if d > 0 else 'up'} candle before the move that broke {fmt(e.price, b.digits)}",
                                 top=top, bottom=bottom, touched_at=touched, broken_at=broken,
                                 meta={"where": where, "range_zone": (rng_bottom, rng_top), "pivot_zone": (bottom, top),
                                       "rule_a": bool(rule_a), "rule_b": rule_b, "rule_d": True, "break": e.kind,
                                       "swept_liquidity": swept,
                                       "in_discount" if d > 0 else "in_premium": bool(pos < 0.5 if d > 0 else pos > 0.5)}))  # fmt: skip
    return out


# ---------------------------------------------------------------- liquidity


def liquidity(b: Bars, sw: list[Detection], tol_atr: float = 0.1, max_gap: int = 100) -> list[Detection]:
    """Equal highs/lows (2+ swings within ``tol_atr`` x ATR(200), at most ``max_gap`` bars apart) and their sweeps:
    a wick beyond the pool and a close back inside."""
    out: list[Detection] = []
    for kind, d in (("swing_high", -1), ("swing_low", 1)):
        pts = [s for s in sw if s.kind == kind]
        used: set[int] = set()
        for j in range(1, len(pts)):
            s2 = pts[j]
            tol = tol_atr * float(b.atr_long[s2.at]) if np.isfinite(b.atr_long[s2.at]) else 0.0
            group = [s for s in pts[:j] if s2.start - s.start <= max_gap and abs(s.price - s2.price) <= tol
                     and s.start not in used]  # fmt: skip
            if not group:
                continue
            group.append(s2)
            used.update(s.start for s in group)
            level = max(s.price for s in group) if d < 0 else min(s.price for s in group)
            after = s2.at
            seg_h, seg_l, seg_c = b.h[after + 1 :], b.l[after + 1 :], b.c[after + 1 :]
            if d < 0:
                sweep = _first((seg_h > level) & (seg_c < level), after + 1)
                taken = _first(seg_c > level, after + 1)
            else:
                sweep = _first((seg_l < level) & (seg_c > level), after + 1)
                taken = _first(seg_c < level, after + 1)
            side = "highs" if d < 0 else "lows"
            pool = Detection("liquidity", d, after, group[0].start, level,
                             f"Equal {side} near {fmt(level, b.digits)} ({len(group)} touches): stop orders likely rest "
                             f"{'above' if d < 0 else 'below'}",
                             touched_at=sweep, broken_at=taken, meta={"touches": len(group)})  # fmt: skip
            out.append(pool)
            if sweep is not None and (taken is None or sweep < taken):
                out.append(Detection("sweep", d, sweep, group[0].start, level,
                                     f"Price pushed {'above' if d < 0 else 'below'} the equal {side} at "
                                     f"{fmt(level, b.digits)} and closed back inside: stops were taken",
                                     meta={"pool_at": after}))  # fmt: skip
    out.sort(key=lambda x: (x.at, x.kind))
    return out


# ---------------------------------------------------------------- flip zones and inducement


def flip_zones(b: Bars, obs: list[Detection], sw: list[Detection]) -> list[Detection]:
    """Demand formed by a CHoCH after a supply zone failed (closed through), confirmed by the next swing low staying
    above the zone (a higher low). Mirror for supply."""
    out: list[Detection] = []
    for z in obs:
        if z.meta.get("break") != "choch" or z.bottom is None or z.top is None:
            continue
        failed = [o for o in obs if o.direction == -z.direction and o.broken_at is not None and o.at < z.at
                  and z.start <= o.broken_at <= z.at]  # fmt: skip
        if not failed:
            continue
        want = "swing_low" if z.direction > 0 else "swing_high"
        conf = next((s for s in sw if s.kind == want and s.at > z.at), None)
        if conf is None:
            continue
        holds = conf.price > z.top if z.direction > 0 else conf.price < z.bottom
        if not holds or (z.broken_at is not None and z.broken_at <= conf.at):
            continue
        out.append(Detection("flip_zone", z.direction, conf.at, z.start, z.price,
                             f"Flip zone {fmt(z.bottom, b.digits)}-{fmt(z.top, b.digits)}: "
                             f"{'buyers' if z.direction > 0 else 'sellers'} took over after the opposite zone failed",
                             top=z.top, bottom=z.bottom, touched_at=z.touched_at if z.touched_at and z.touched_at > conf.at else None,
                             broken_at=z.broken_at, meta={"zone_at": z.at}))  # fmt: skip
    return out


def inducement(b: Bars, obs: list[Detection], minor: list[Detection]) -> list[Detection]:
    """The first minor swing (small k) of the pullback after a break, still above a demand zone (below a supply
    zone) that price has not reached yet: a "trap" level whose stops may be taken before the zone. Experimental.
    Only the first one counts, so later swings cannot change it (no repainting)."""
    out: list[Detection] = []
    for z in obs:
        if z.top is None or z.bottom is None or z.meta.get("where") == "near":
            continue
        want = "swing_low" if z.direction > 0 else "swing_high"
        s = next((m for m in minor if m.kind == want and m.start > z.at), None)
        if s is None or (z.touched_at is not None and z.touched_at <= s.at):
            continue
        if not (s.price > z.top if z.direction > 0 else s.price < z.bottom):
            continue
        out.append(Detection("inducement", z.direction, s.at, s.start, s.price,
                             f"Minor {'low' if z.direction > 0 else 'high'} at {fmt(s.price, b.digits)} before the "
                             f"zone at {fmt(z.price, b.digits)}: its stops may be taken first",
                             meta={"zone_at": z.at}))  # fmt: skip
    out.sort(key=lambda x: (x.at, x.start))
    return out
