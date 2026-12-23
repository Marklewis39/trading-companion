"""Smart-money setups (S8 ICT-style, S12 the "5-box" mechanical plan). Both experimental: they must beat a
random-entry baseline in T14 before they may trade live."""

from __future__ import annotations

from typing import Any

from app.analysis.features import Detection
from app.strategies.base import OrderKind, Param, Rationale, Signal, Strategy
from app.strategies.context import StrategyContext

KILL_ZONES = {"london": (7, 10), "new_york": (12, 15)}  # UTC hours, start inclusive / end exclusive


def _in_zone(hour: int, zones: tuple[str, ...]) -> str | None:
    for z in zones:
        a, b = KILL_ZONES[z]
        if a <= hour < b:
            return z
    return None


def _entry_price(zone: Detection, side: int, mode: str) -> float:
    top, bot = float(zone.top or zone.price), float(zone.bottom or zone.price)
    if mode == "midpoint":
        return (top + bot) / 2
    return top if side > 0 else bot  # "risk": limit at the near edge of the zone


class IctSetup(Strategy):
    """S8: HTF bias, liquidity sweep, change of character, entry at a fresh FVG / order block in discount."""

    id = "s8_smc_ict"
    name = "Smart-money setup (sweep + CHoCH + zone)"
    description = ("Follows the bigger-timeframe direction. Waits for price to run the stops below equal lows (for a "
                   "buy), then for the structure to turn up, then places a limit order at a fresh gap or demand zone "
                   "in the cheap half of the range, during the London or New York session. Stop beyond the sweep, "
                   "target the stops resting on the other side.")  # fmt: skip
    evidence_grade = "experimental"
    family = "smc"
    timeframes = frozenset({"M5", "M15", "M30", "H1"})
    suitable_regimes = frozenset({"trend", "range", "unclear"})  # direction comes from the bigger timeframe
    expectation = ("Popular online but unproven: about a third of setups win with targets of 2-4R. It stays on paper "
                   "until it beats random entries in the validation lab.")  # fmt: skip
    params = (
        Param(
            "entry_mode",
            "risk",
            choices=("risk", "midpoint", "confirmation"),
            help="risk: limit at the zone edge; midpoint: 50% of the zone; confirmation: market after a close "
            "back out of the zone",
        ),
        Param("require_sweep", True, help="Need a liquidity sweep first"),
        Param("require_premium_discount", True, help="Buy only in discount, sell only in premium"),
        Param("kill_zones", ("london", "new_york"), help="Sessions (UTC) when setups are taken"),
        Param("lookback", 40, 10, 120, help="Bars to look back for the sweep"),
        Param("min_r", 1.5, 1.0, 4.0, help="Skip setups whose target is closer than this many R"),
        Param(
            "target_front_run",
            0.0,
            0.0,
            1.0,
            help="Take profit this many ATR before the target level: price often stops just short of it",
        ),
        Param(
            "avoid_pool_within",
            0.0,
            0.0,
            3.0,
            help="Skip if equal highs (for a sell) or equal lows (for a buy) sit within this many ATR on the "
            "stop side: price is often pulled to them first. 0 turns the check off",
        ),
        Param(
            "zone_swept",
            "off",
            choices=("off", "require", "extreme"),
            help="Did the entry zone itself take out stops? require: use only zones that did; extreme: if the "
            "newest zone did not, wait at the furthest zone instead, where price tends to turn after the stops "
            "are taken; off: no check",
        ),
        Param("expires", 12, 3, 48, help="Cancel the limit order after this many bars"),
    )

    def warmup(self) -> int:
        return 250

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        if ctx.trade is not None:
            return []
        zone_name = _in_zone(ctx.time.hour, tuple(self.p["kill_zones"]))
        if zone_name is None:
            return []
        look = self.p["lookback"]
        sweeps = ctx.detections("sweep", within=look)
        breaks = ctx.detections("choch", "bos", within=look)
        if not breaks:
            return []
        brk = breaks[-1]
        side = brk.direction
        sweep = next((s for s in reversed(sweeps) if s.direction == side and s.at <= brk.at), None)
        if self.p["require_sweep"] and sweep is None:
            return []
        if self.p["require_premium_discount"]:
            pd_ = ctx.premium
            if pd_ != pd_ or (side > 0 and pd_ >= 0.5) or (side < 0 and pd_ <= 0.5):
                return []
        start = sweep.at if sweep is not None else brk.at - look
        zones = [z for z in ctx.detections("fvg", "order_block", within=look)
                 if z.direction == side and z.at >= start and z.touched_at is None and z.broken_at is None
                 and (z.top or 0) > 0]  # fmt: skip
        used: set[Any] = ctx.state.setdefault("used", set())
        zones = [z for z in zones if (z.kind, z.at, z.start) not in used]
        if not zones:
            return []
        bias = ctx.htf_bias()
        if bias and bias != side:
            return []
        swept_mode = self.p["zone_swept"]
        if swept_mode == "require":
            zones = [z for z in zones if z.meta.get("swept_liquidity")]
            if not zones:
                return []
        zone = zones[-1]
        fallback = swept_mode == "extreme" and not zone.meta.get("swept_liquidity")
        if fallback:  # stops still untaken: price tends to run through the near zone to the furthest one
            zone = min(zones, key=lambda z: float(z.top or 0) if side > 0 else -float(z.bottom or 0))
        mode = self.p["entry_mode"]
        a = ctx.atr
        c = ctx.close
        price = _entry_price(zone, side, mode)
        order: OrderKind = "limit"
        if mode == "confirmation":
            price, order = c, "market"
        elif (price - c) * side >= 0:
            return []  # price is already past the zone edge: a limit there would fill at once
        ext = (float(ctx.f.bars.l[sweep.at]) if side > 0 else float(ctx.f.bars.h[sweep.at])) if sweep else (
            float(zone.bottom or price) if side > 0 else float(zone.top or price))  # fmt: skip
        if fallback:
            edge = float(zone.bottom or price) if side > 0 else float(zone.top or price)
            ext = min(ext, edge) if side > 0 else max(ext, edge)
        stop = ext - side * 0.1 * a
        if (price - stop) * side <= 0:
            return []  # the sweep is not beyond the zone: no logical place for the stop
        near = self.p["avoid_pool_within"] * a
        against = [p for p in ctx.detections("liquidity") if p.direction == side and p.broken_at is None
                   and 0 < (price - p.price) * side <= near]  # fmt: skip
        if against:
            return []  # untaken stops just behind the entry: price tends to run them before moving our way
        pools = [p for p in ctx.detections("liquidity") if p.direction == -side and p.broken_at is None
                 and (p.price - price) * side > 0]  # fmt: skip
        if pools:
            target = min(pools, key=lambda p: abs(p.price - price)).price
            tgt_txt = f"the stops resting at {self.px(ctx, target)}"
        else:
            sw = [s for s in ctx.f.analysis.swing_list if s.at <= ctx.t and
                  s.kind == ("swing_high" if side > 0 else "swing_low") and (s.price - price) * side > 0]  # fmt: skip
            if not sw:
                return []
            target = sw[-1].price
            tgt_txt = f"the last swing {'high' if side > 0 else 'low'} at {self.px(ctx, target)}"
        if self.p["target_front_run"] > 0:
            target -= side * self.p["target_front_run"] * a
            tgt_txt += f", taken {self.p['target_front_run']:g} ATR early"
        risk = abs(price - stop)
        if risk <= 0 or (target - price) * side / risk < self.p["min_r"]:
            return []
        used.add((zone.kind, zone.at, zone.start))
        why = Rationale()
        if bias:
            why.note(f"The bigger timeframe points {'up' if side > 0 else 'down'}")
        if sweep is not None:
            why.note(f"Liquidity sweep: {sweep.text}")
        why.note(f"Structure turned: {brk.text}")
        why.note(f"Entry zone: {zone.text}")
        if fallback:
            why.note("The nearer zone had not taken out any stops, so the order waits at the furthest zone")
        elif swept_mode != "off":
            why.note("The entry zone took out stops before the move")
        if self.p["require_premium_discount"]:
            why.note(f"Price is in the {'discount' if side > 0 else 'premium'} half of the range")
        why.note(f"{zone_name.replace('_', ' ').title()} session")
        conf = (
            0.4
            + (0.05 if bias else 0.0)
            + (0.05 if zone.kind == "order_block" and zone.meta.get("swept_liquidity") else 0.0)
        )
        return [self.entry(ctx, side, stop=stop, targets=[target], why=why, confidence=conf, price=price,
                           order_type=order, expires=self.p["expires"],
                           exit_plan=f"Stop beyond the sweep; target {tgt_txt}.")]  # fmt: skip


class FiveBoxPlan(Strategy):
    """S12: BOS trend, pullback into discount/premium, zone that swept liquidity, limit at its edge, TP 3R."""

    id = "s12_smc_5box"
    name = "Smart-money 5-box plan"
    description = ("M15, major FX pairs, London session. (1) a break of structure shows the trend; (2) price pulls "
                   "back into the cheap half (to buy) or expensive half (to sell); (3-4) a zone that took out "
                   "liquidity; (5) a limit order at the zone edge, stop just beyond it, target 3R, then left alone.")  # fmt: skip
    evidence_grade = "experimental"
    family = "smc"
    asset_classes = frozenset({"fx"})
    timeframes = frozenset({"M15"})
    suitable_regimes = frozenset({"trend", "unclear"})
    expectation = (
        "A course's mechanical plan: about 30% winners at 3R if it works at all. Paper until T14 says so."
    )
    params = (
        Param("symbols", ("EURUSD", "GBPUSD", "AUDUSD"), help="Pairs the plan is meant for"),
        Param("sessions", ("london", "new_york"), help="London first, New York as fallback (UTC hours)"),
        Param("target_r", 3.0, 1.5, 5.0),
        Param("min_stop_pips", 2.0, 0.5, 10.0),
        Param(
            "zone_method", "range", choices=("range", "pivot"), help="Whole candle range, or the pivot body"
        ),
        Param("expires", 16, 4, 64),
    )

    def warmup(self) -> int:
        return 250

    def on_bar(self, ctx: StrategyContext) -> list[Signal]:
        if ctx.trade is not None:
            return []
        sym = ctx.f.symbol.upper().replace(".", "")
        if not any(sym.startswith(s) for s in self.p["symbols"]):
            return []
        sess = _in_zone(ctx.time.hour, tuple(self.p["sessions"]))
        if sess is None:
            return []
        bos = [d for d in ctx.detections("bos", within=200)]
        if not bos:
            return []
        b = bos[-1]
        side = b.direction
        why = Rationale()
        why.note(f"Box 1, trend: {b.text}")
        pd_ = ctx.premium
        if not why.check(pd_ == pd_ and (pd_ < 0.5 if side > 0 else pd_ > 0.5),
                         f"Box 2, pullback: price is in the {'discount' if side > 0 else 'premium'} half"):  # fmt: skip
            return []
        used: set[Any] = ctx.state.setdefault("used", set())
        zones = [z for z in ctx.detections("order_block", within=300)
                 if z.direction == side and z.meta.get("swept_liquidity") and z.touched_at is None
                 and z.broken_at is None and (z.kind, z.at, z.start) not in used]  # fmt: skip
        if not zones:
            return []
        z = zones[-1]
        lo, hi = z.meta["range_zone"] if self.p["zone_method"] == "range" else z.meta["pivot_zone"]
        why.note("Box 3-4: the zone took out liquidity before the move")
        price = hi if side > 0 else lo
        if (price - ctx.close) * side >= 0:
            return []
        buf = max(self.p["min_stop_pips"] * ctx.pip, 0.0)
        stop = lo - buf if side > 0 else hi + buf
        target = price + side * self.p["target_r"] * abs(price - stop)
        used.add((z.kind, z.at, z.start))
        why.note(f"Box 5: limit at {self.px(ctx, price)}, stop {self.px(ctx, stop)}, target {self.p['target_r']:g}R "
                 f"({sess.replace('_', ' ').title()} session)")  # fmt: skip
        return [self.entry(ctx, side, stop=stop, targets=[target], why=why, confidence=0.4, price=price,
                           order_type="limit", expires=self.p["expires"],
                           exit_plan="Set and forget: stop or target, nothing in between.")]  # fmt: skip
