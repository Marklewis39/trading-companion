"""Fast path for parameter sweeps (T13, used by T14): one strategy on one market, compiled with numba.

It mirrors the event engine's rules so the two agree (checked in the tests): decisions on a closed bar act at the
next open; spread and slippage are in the fill prices; stop before target when a bar touches both; gaps fill at
the open; swaps at rollovers (triple on the contract's weekday); commission per lot per side; sizing = equity x
risk per trade over the stop distance, floored to the lot step, halved after a loss streak; no averaging down;
no target closer than the minimum reward/risk; at most ``max_open_positions``; the cooldown after a loss streak;
the stop-distance checks (percent of price, pips, spreads, ATR noise, spread share of the stop).

What it leaves out (the event engine has them): daily/weekly loss locks, drawdown halt, portfolio and correlation
heat across markets, news blocks, margin, the cost-to-target check.
Use the event engine for the final word on any result.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd

from app.analysis.indicators._kernels import jit
from app.domain import SwapMode
from app.domain.market_hours import rollovers_between, swap_multiplier
from app.domain.sizing import value_per_price_unit
from app.lab.backtest.engine import BacktestConfig, Market, _px, features_for
from app.lab.backtest.fx import with_rates
from app.lab.costs import Slippage, spread_series
from app.strategies import Signal, Strategy, run

Arr = np.ndarray[Any, np.dtype[np.float64]]
IArr = np.ndarray[Any, np.dtype[np.int64]]
SLOTS = 32


@dataclass
class FastInputs:
    """Everything the compiled loop needs, as plain arrays (prices already on the tick grid)."""

    o: Arr
    h: Arr
    lo: Arr
    c: Arr
    spread: Arr
    slip: Arr
    nights_before: Arr
    nights_in: Arr
    times: pd.DatetimeIndex
    t_open: Arr  # seconds since the epoch
    t_close: Arr
    atr: Arr
    vpu: Arr  # account money per 1.0 price move per lot, at each bar's open
    vpu_close: Arr  # the same at each bar's close
    lot_step: float
    lot_min: float
    lot_max: float
    swap_long: Arr  # account money per lot per night, per bar
    swap_short: Arr
    tick: float
    pip: float
    crypto: bool
    slip_end: float  # slippage when the test closes what is still open, at the last close


@dataclass
class FastResult:
    equity: Arr  # at each bar close
    nets: Arr  # per closed trade, in closing order
    total_return: float
    trades: int
    entry_bar: IArr | None = None  # per closed trade: the bar it was filled on
    exit_bar: IArr | None = None  # the bar it closed on (n = closed at the end of the test)
    risk: Arr | None = None  # money at risk when it was placed (stop distance x value x lots)

    @property
    def r(self) -> Arr:
        """Each trade's result in R (net over the risk it was opened with)."""
        if self.risk is None:
            return np.zeros(0)
        return np.where(self.risk > 0, self.nets / np.where(self.risk > 0, self.risk, 1.0), 0.0)


def prepare(market: Market, cfg: BacktestConfig) -> FastInputs:
    market = with_rates([market], cfg.timeframe, cfg.currency)[0]
    spec, tf, costs = market.spec, cfg.timeframe, cfg.costs
    f = features_for(market, tf)
    tick = float(spec.tick_size)

    def grid(a: Arr) -> Arr:
        return np.array([float(_px(x, spec)) for x in a])

    o, h, lo, c = (grid(f.df[k].to_numpy(float)) for k in ("open", "high", "low", "close"))
    h, lo = np.maximum.reduce([h, o, c]), np.minimum.reduce([lo, o, c])
    spread = grid(spread_series(f.df, spec, tf, costs))
    atr = f.ind("atr", 14)
    news = [e.time_utc for e in market.events if e.impact.value == "high"]
    slip = Slippage(costs, news)
    slip.add(spec.symbol, f.close_time, atr)
    t_open = pd.DatetimeIndex(pd.to_datetime(f.df["ts_open"], utc=True))
    t_close = f.close_time
    s = np.array([float(slip(spec, t.to_pydatetime())) for t in t_open])
    slip_end = float(slip(spec, t_close[-1].to_pydatetime())) if len(t_close) else 0.0
    nb, ni = np.zeros(len(o)), np.zeros(len(o))
    swaps = costs.enabled and spec.swap_mode is not SwapMode.NONE and not spec.is_24_7
    k = costs.multiple  # cost stress: charges grow, credits do not
    sw_long = float(spec.swap_long) * (k if spec.swap_long < 0 else 1.0)
    sw_short = float(spec.swap_short) * (k if spec.swap_short < 0 else 1.0)
    if market.rates is None:
        vpu = np.full(len(o), float(value_per_price_unit(spec, Decimal(1), cfg.currency)))
        vpu_close = vpu
    else:
        own = float(value_per_price_unit(spec, Decimal(1), spec.tick_value_ccy))
        at_open, at_close = market.rates.at(t_open), market.rates.at(t_close)
        vpu, vpu_close = own * at_open, own * at_close
    if spec.swap_mode is not SwapMode.MONEY:
        per_night = float(spec.point) * vpu  # points -> money per lot
    elif market.rates is not None and (spec.swap_ccy or spec.tick_value_ccy) != cfg.currency:
        per_night = market.rates.at(t_open)
    else:
        per_night = np.ones(len(o))
    if swaps:
        for j in range(len(o)):
            if j > 0:
                nb[j] = sum(swap_multiplier(r, spec.swap_triple_weekday)
                            for r in rollovers_between(t_close[j - 1].to_pydatetime(), t_open[j].to_pydatetime()))  # fmt: skip
            ni[j] = sum(swap_multiplier(r, spec.swap_triple_weekday)
                        for r in rollovers_between(t_open[j].to_pydatetime(), t_close[j].to_pydatetime()))  # fmt: skip
    return FastInputs(o=o, h=h, lo=lo, c=c, spread=spread, slip=s, nights_before=nb, nights_in=ni, times=t_open,
                      t_open=t_open.as_unit("s").asi8.astype(float), t_close=t_close.as_unit("s").asi8.astype(float),
                      atr=np.array([float(_px(a, spec)) if np.isfinite(a) and a > 0 else 0.0 for a in atr]), vpu=vpu,
                      vpu_close=vpu_close,
                      lot_step=float(spec.lot_step), lot_min=float(spec.lot_min), lot_max=float(spec.lot_max),
                      swap_long=sw_long * per_night if swaps else np.zeros(len(o)),
                      swap_short=sw_short * per_night if swaps else np.zeros(len(o)), tick=tick,
                      pip=float(spec.pip_size), slip_end=slip_end, crypto=spec.asset_class.value in ("crypto_spot", "crypto_perp"))  # fmt: skip


def signal_arrays(signals: list[Signal], n: int, inp: FastInputs, market: Market,
                  ) -> tuple[Arr, Arr, Arr, Arr, Arr, Arr, Arr]:  # fmt: skip
    """Per decision bar: side (+1/-1/0), type (0 market, 1 limit, 2 stop), price, stop, target, expiry, exit."""
    side, kind, px, stop, tgt, exp, ext = (np.zeros(n), np.zeros(n), np.full(n, np.nan), np.full(n, np.nan),
                                           np.full(n, np.nan), np.zeros(n), np.zeros(n))  # fmt: skip
    spec = market.spec
    for s in signals:
        if s.kind == "exit":
            ext[s.at] = 1
            continue
        side[s.at] = 1 if s.side == "buy" else -1
        kind[s.at] = {"market": 0, "limit": 1, "stop": 2}[s.order_type]
        px[s.at] = float(_px(s.entry, spec))
        stop[s.at] = float(_px(s.stop, spec)) if s.stop else np.nan
        tgt[s.at] = float(_px(s.targets[0], spec)) if s.targets else np.nan
        exp[s.at] = s.expires_bars or 0
    return side, kind, px, stop, tgt, exp, ext


def simulate(signals: list[Signal] | Strategy, market: Market, cfg: BacktestConfig,
             inputs: FastInputs | None = None) -> FastResult:  # fmt: skip
    inp = inputs or prepare(market, cfg)
    if isinstance(signals, Strategy):
        signals = strategy_signals(signals, market, cfg)
    return simulate_arrays(signal_arrays(signals, len(inp.o), inp, market), cfg, inp)


def strategy_signals(strategy: Strategy, market: Market, cfg: BacktestConfig) -> list[Signal]:
    f = features_for(market, cfg.timeframe)
    start = 0 if cfg.trade_from is None else int(f.close_time.searchsorted(pd.Timestamp(cfg.trade_from)))
    return run(strategy, f, start=start, gate_regime=cfg.gate_regime).signals


def simulate_arrays(arrs: tuple[Arr, Arr, Arr, Arr, Arr, Arr, Arr], cfg: BacktestConfig,
                    inp: FastInputs) -> FastResult:  # fmt: skip
    """Run the compiled loop on ready-made signal arrays (T14 re-uses one strategy's arrays at several costs)."""
    n = len(inp.o)
    rs = cfg.risk
    comm = float(cfg.costs.commission_per_lot_side) * cfg.costs.multiple if cfg.costs.enabled else 0.0
    eq, nets, e_bar, x_bar, risk = _loop(inp.o, inp.h, inp.lo, inp.c, inp.spread, inp.slip, inp.nights_before, inp.nights_in, *arrs,
                     float(cfg.start_balance), float(rs.risk_per_trade), int(rs.step_down_after_losses), comm, inp.vpu, inp.vpu_close,
                     inp.lot_step, inp.lot_min, inp.lot_max, inp.swap_long, inp.swap_short, float(rs.min_reward_risk),
                     int(rs.max_open_positions), inp.t_open, inp.t_close, int(rs.cooldown_after_losses),
                     float(rs.cooldown_minutes) * 60.0, inp.atr, float(rs.min_stop_pct),
                     float(rs.max_stop_pct_crypto if inp.crypto else rs.max_stop_pct),
                     float(rs.min_stop_pips) * inp.pip, float(rs.min_stop_spreads), float(rs.min_stop_atr),
                     float(rs.max_spread_to_stop), inp.slip_end)  # fmt: skip
    return FastResult(equity=eq, nets=nets, total_return=float(eq[-1] / float(cfg.start_balance) - 1) if n else 0.0,
                      trades=len(nets), entry_bar=e_bar, exit_bar=x_bar, risk=risk)  # fmt: skip


@jit
def _floor_step(x: float, step: float) -> float:
    return math.floor(x / step + 1e-9) * step


@jit
def _loop(o: Arr, h: Arr, lo: Arr, c: Arr, spr: Arr, slp: Arr, nb: Arr, ni: Arr, side: Arr, kind: Arr, px: Arr,
          stop: Arr, tgt: Arr, exp: Arr, ext: Arr, bal0: float, risk: float, step_after: int, comm: float, v_open: Arr,
          v_close: Arr,
          lot_step: float, lot_min: float, lot_max: float, swl: Arr, sws: Arr, min_rr: float,
          max_open: int, t_open: Arr, t_close: Arr, cool_after: int, cool_s: float, atr: Arr, min_pct: float,
          max_pct: float, min_abs: float, min_spreads: float, min_atr: float, max_spread_stop: float,
          slip_end: float) -> tuple[Arr, Arr, IArr, IArr, Arr]:  # fmt: skip
    n = o.shape[0]
    # open positions: side, lots, open price, stop, target, accrued (swap + commission), full (opened before bar)
    p_side = np.zeros(SLOTS)
    p_lots = np.zeros(SLOTS)
    p_open = np.zeros(SLOTS)
    p_sl = np.full(SLOTS, np.nan)
    p_tp = np.full(SLOTS, np.nan)
    p_acc = np.zeros(SLOTS)
    p_full = np.zeros(SLOTS)
    p_in = np.zeros(SLOTS, np.int64)  # bar filled on
    p_risk = np.zeros(SLOTS)  # money at risk when placed
    # pending orders: side, kind, price, lots, stop, target, bars left
    w_side = np.zeros(SLOTS)
    w_kind = np.zeros(SLOTS)
    w_px = np.zeros(SLOTS)
    w_lots = np.zeros(SLOTS)
    w_sl = np.full(SLOTS, np.nan)
    w_tp = np.full(SLOTS, np.nan)
    w_left = np.zeros(SLOTS)
    w_risk = np.zeros(SLOTS)
    eq = np.zeros(n)
    nets = np.zeros(4 * n + 8)
    t_in = np.zeros(4 * n + 8, np.int64)
    t_out = np.zeros(4 * n + 8, np.int64)
    t_risk = np.zeros(4 * n + 8)
    n_nets = 0
    bal = bal0
    streak = 0
    last_loss = -1e18
    for j in range(n):
        sp = spr[j]
        sl_ = slp[j]
        vpu, sw_long, sw_short = v_open[j], swl[j], sws[j]  # currency rates move from bar to bar
        # 1. swaps between the last close and this open
        if nb[j] != 0.0:
            for k in range(SLOTS):
                if p_side[k] != 0:
                    amt = (sw_long if p_side[k] > 0 else sw_short) * p_lots[k] * nb[j]
                    bal += amt
                    p_acc[k] += amt
        closed_now = np.zeros(SLOTS)  # net of trades closed during this bar (streak updates at the close)
        closed_in = np.zeros(SLOTS, np.int64)
        closed_risk = np.zeros(SLOTS)
        n_closed = 0
        # 2. strategy exit decided on the previous bar: close at this open, cancel its pending orders
        if j > 0 and ext[j - 1] != 0:
            for k in range(SLOTS):
                if p_side[k] != 0:
                    fill = o[j] - sl_ if p_side[k] > 0 else o[j] + sp + sl_
                    pnl = (fill - p_open[k]) * p_side[k] * vpu * p_lots[k]
                    bal += pnl - comm * p_lots[k]
                    closed_now[n_closed] = pnl - comm * p_lots[k] + p_acc[k]
                    closed_in[n_closed], closed_risk[n_closed] = p_in[k], p_risk[k]
                    n_closed += 1
                    p_side[k] = 0.0
                w_side[k] = 0.0
        # 3. entry decided on the previous bar
        if j > 0 and side[j - 1] != 0:
            d = side[j - 1]
            equity = bal
            n_open = 0
            averaging = False
            for k in range(SLOTS):
                if p_side[k] != 0:
                    n_open += 1
                    now_px = o[j] if p_side[k] > 0 else o[j] + sp
                    equity += (now_px - p_open[k]) * p_side[k] * vpu * p_lots[k]
                    if p_side[k] == d and (now_px - p_open[k]) * p_side[k] < 0:
                        averaging = True
            ask, bid = o[j] + sp, o[j]
            kd = kind[j - 1]
            ref = (ask if d > 0 else bid) if kd == 0 else px[j - 1]
            cooling = streak >= cool_after and t_open[j] < last_loss + cool_s
            ok = not averaging and not cooling and n_open < max_open and not np.isnan(stop[j - 1])
            if ok and kd == 1:
                ok = ref < ask if d > 0 else ref > bid
            if ok and kd == 2:
                ok = ref > ask if d > 0 else ref < bid
            dist = abs(ref - stop[j - 1]) if ok else 0.0
            if ok and (dist <= 0 or (stop[j - 1] - ref) * d >= 0):
                ok = False
            if ok and not np.isnan(tgt[j - 1]) and abs(tgt[j - 1] - ref) / dist < min_rr:
                ok = False
            if (
                ok
            ):  # the risk manager's stop-distance checks (wide stops are declared by strategies: no ATR cap)
                pct = dist / ref
                if (
                    pct < min_pct
                    or dist < max(min_abs, min_spreads * sp)
                    or pct > max_pct
                    or (atr[j - 1] > 0 and dist < min_atr * atr[j - 1])
                    or sp > max_spread_stop * dist
                ):
                    ok = False
            r = risk / 2.0 if streak >= step_after else risk
            lots = _floor_step(min(equity * r / (dist * vpu), lot_max), lot_step) if ok else 0.0
            if ok and lots >= lot_min - 1e-12:
                if kd == 0:
                    fill = ask + sl_ if d > 0 else bid - sl_
                    for k in range(SLOTS):
                        if p_side[k] == 0:
                            p_side[k], p_lots[k], p_open[k] = d, lots, fill
                            p_sl[k], p_tp[k], p_acc[k], p_full[k] = stop[j - 1], tgt[j - 1], -comm * lots, 1.0
                            p_in[k], p_risk[k] = j, dist * vpu * lots
                            break
                    bal -= comm * lots
                else:
                    for k in range(SLOTS):
                        if w_side[k] == 0:
                            w_side[k], w_kind[k], w_px[k], w_lots[k] = d, kd, ref, lots
                            w_sl[k], w_tp[k] = stop[j - 1], tgt[j - 1]
                            w_risk[k] = dist * vpu * lots
                            w_left[k] = exp[j - 1] if exp[j - 1] > 0 else 1e9
                            break
        for k in range(SLOTS):
            if p_side[k] != 0 and p_full[k] == 0.0:
                p_full[k] = 1.0  # opened on an earlier bar
        # 4. pending orders triggered inside this bar (positions opened here: stop only, no gap/target check)
        ao, al, ah = o[j] + sp, lo[j] + sp, h[j] + sp
        for k in range(SLOTS):
            if w_side[k] == 0:
                continue
            p = w_px[k]
            fill = np.nan
            if w_side[k] > 0 and w_kind[k] == 1:
                fill = ao if ao <= p else (p if al <= p else np.nan)
            elif w_side[k] > 0 and w_kind[k] == 2:
                fill = ao + sl_ if ao >= p else (p + sl_ if ah >= p else np.nan)
            elif w_side[k] < 0 and w_kind[k] == 1:
                fill = o[j] if o[j] >= p else (p if h[j] >= p else np.nan)
            elif w_side[k] < 0 and w_kind[k] == 2:
                fill = o[j] - sl_ if o[j] <= p else (p - sl_ if lo[j] <= p else np.nan)
            if np.isnan(fill):
                continue
            for q in range(SLOTS):
                if p_side[q] == 0:
                    p_side[q], p_lots[q], p_open[q] = w_side[k], w_lots[k], fill
                    p_sl[q], p_tp[q], p_acc[q], p_full[q] = w_sl[k], w_tp[k], -comm * w_lots[k], 0.0
                    p_in[q], p_risk[q] = j, w_risk[k]
                    break
            bal -= comm * w_lots[k]
            w_side[k] = 0.0
        # 5. stops and targets
        for k in range(SLOTS):
            if p_side[k] == 0:
                continue
            full = p_full[k] > 0
            slv, tpv = p_sl[k], p_tp[k]
            fill = np.nan
            if p_side[k] > 0:
                if not np.isnan(slv) and full and o[j] <= slv:
                    fill = o[j] - sl_
                elif not np.isnan(slv) and lo[j] <= slv:
                    fill = slv - sl_
                elif not np.isnan(tpv) and full and o[j] >= tpv:
                    fill = o[j]
                elif not np.isnan(tpv) and full and h[j] >= tpv:
                    fill = tpv
            else:
                if not np.isnan(slv) and full and ao >= slv:
                    fill = ao + sl_
                elif not np.isnan(slv) and ah >= slv:
                    fill = slv + sl_
                elif not np.isnan(tpv) and full and ao <= tpv:
                    fill = ao
                elif not np.isnan(tpv) and full and al <= tpv:
                    fill = tpv
            if not np.isnan(fill):
                pnl = (fill - p_open[k]) * p_side[k] * vpu * p_lots[k]
                bal += pnl - comm * p_lots[k]
                closed_now[n_closed] = pnl - comm * p_lots[k] + p_acc[k]
                closed_in[n_closed], closed_risk[n_closed] = p_in[k], p_risk[k]
                n_closed += 1
                p_side[k] = 0.0
            p_full[k] = 1.0
        # 6. swaps inside the bar, for positions still open at the close
        if ni[j] != 0.0:
            for k in range(SLOTS):
                if p_side[k] != 0:
                    amt = (sw_long if p_side[k] > 0 else sw_short) * p_lots[k] * ni[j]
                    bal += amt
                    p_acc[k] += amt
        # pending orders that ran out of bars
        for k in range(SLOTS):
            if w_side[k] != 0:
                if w_left[k] <= 1:
                    w_side[k] = 0.0
                else:
                    w_left[k] -= 1
        # 7. equity at the close; the risk ledger hears about closed trades now
        e, vpu = bal, v_close[j]
        for k in range(SLOTS):
            if p_side[k] != 0:
                now_px = c[j] if p_side[k] > 0 else c[j] + sp
                e += (now_px - p_open[k]) * p_side[k] * vpu * p_lots[k]
        eq[j] = e
        for k in range(n_closed):
            x = closed_now[k]
            nets[n_nets] = x
            t_in[n_nets], t_out[n_nets], t_risk[n_nets] = closed_in[k], j, closed_risk[k]
            n_nets += 1
            if x < 0:
                streak += 1
                last_loss = t_close[j]
            elif x > 0:
                streak = 0
    # the test ends: close what is still open at the last close
    if n > 0:
        vpu = v_close[n - 1]
        for k in range(SLOTS):
            if p_side[k] != 0:
                fill = c[n - 1] - slip_end if p_side[k] > 0 else c[n - 1] + spr[n - 1] + slip_end
                pnl = (fill - p_open[k]) * p_side[k] * vpu * p_lots[k]
                bal += pnl - comm * p_lots[k]
                nets[n_nets] = pnl - comm * p_lots[k] + p_acc[k]
                t_in[n_nets], t_out[n_nets], t_risk[n_nets] = p_in[k], n, p_risk[k]
                n_nets += 1
                p_side[k] = 0.0
        eq[n - 1] = bal
    return eq, nets[:n_nets], t_in[:n_nets], t_out[:n_nets], t_risk[:n_nets]
