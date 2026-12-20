"""Streaming (incremental) versions for live trading: feed one closed bar at a time with ``update``.
Each gives the same values as the batch function over the full history (tested), using O(1) or O(window)
work per bar."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

NAN = float("nan")


class Ema:
    """EMA (alpha=2/(n+1)) or Wilder RMA (alpha=1/n), seeded with the SMA of the first n values."""

    def __init__(self, n: int, alpha: float | None = None) -> None:
        self.n = n
        self.alpha = alpha if alpha is not None else 2.0 / (n + 1)
        self._seed: list[float] = []
        self.value = NAN

    def update(self, x: float) -> float:
        if math.isnan(x):
            return self.value
        if math.isnan(self.value):
            self._seed.append(x)
            if len(self._seed) == self.n:
                s = 0.0
                for v in self._seed:
                    s += v
                self.value = s / self.n
            return self.value
        self.value = self.alpha * x + (1.0 - self.alpha) * self.value
        return self.value


def Rma(n: int) -> Ema:
    return Ema(n, 1.0 / n)


class Sma:
    def __init__(self, n: int) -> None:
        self.n = n
        self._w: deque[float] = deque()
        self._sum = 0.0
        self.value = NAN

    def update(self, x: float) -> float:
        if math.isnan(x):
            self._w.clear()
            self._sum = 0.0
            self.value = NAN
            return NAN
        self._w.append(x)
        self._sum += x
        if len(self._w) > self.n:
            self._sum -= self._w.popleft()
        self.value = self._sum / self.n if len(self._w) == self.n else NAN
        return self.value


class Window:
    def __init__(self, n: int) -> None:
        self.n = n
        self.items: deque[float] = deque(maxlen=n)

    def push(self, x: float) -> bool:
        self.items.append(x)
        return len(self.items) == self.n


class Rsi:
    def __init__(self, n: int = 14) -> None:
        self._gain, self._loss = Rma(n), Rma(n)
        self._prev = NAN
        self.value = NAN

    def update(self, close: float) -> float:
        if not math.isnan(self._prev):
            d = close - self._prev
            ag = self._gain.update(d if d > 0 else 0.0)
            al = self._loss.update(-d if d < 0 else 0.0)
            if not math.isnan(ag):
                if al == 0:
                    self.value = 100.0 if ag > 0 else 50.0
                else:
                    self.value = 100.0 - 100.0 / (1.0 + ag / al)
        self._prev = close
        return self.value


class TrueRange:
    def __init__(self) -> None:
        self._prev_close = NAN

    def update(self, high: float, low: float, close: float) -> float:
        hl = high - low
        tr = (
            hl
            if math.isnan(self._prev_close)
            else max(hl, abs(high - self._prev_close), abs(low - self._prev_close))
        )
        self._prev_close = close
        return tr


class Atr:
    def __init__(self, n: int = 14) -> None:
        self._tr = TrueRange()
        self._rma = Rma(n)
        self.value = NAN

    def update(self, high: float, low: float, close: float) -> float:
        self.value = self._rma.update(self._tr.update(high, low, close))
        return self.value


class Macd:
    def __init__(self, fast: int = 12, slow: int = 26, signal: int = 9) -> None:
        self._f, self._s, self._sig = Ema(fast), Ema(slow), Ema(signal)
        self.value: dict[str, float] = {"macd": NAN, "signal": NAN, "hist": NAN, "ppo": NAN}

    def update(self, close: float) -> dict[str, float]:
        f, s = self._f.update(close), self._s.update(close)
        line = f - s
        sig = self._sig.update(line)
        ppo = 100.0 * line / s if s else NAN
        self.value = {"macd": line, "signal": sig, "hist": line - sig, "ppo": ppo}
        return self.value


class Dmi:
    def __init__(self, n: int = 14, adx_smoothing: int = 14) -> None:
        self._tr, self._p, self._m = Rma(n), Rma(n), Rma(n)
        self._adx = Rma(adx_smoothing)
        self._prev: tuple[float, float, float] | None = None
        self.value: dict[str, float] = {"plus_di": NAN, "minus_di": NAN, "adx": NAN}

    def update(self, high: float, low: float, close: float) -> dict[str, float]:
        if self._prev is not None:
            ph, pl, pc = self._prev
            up, down = high - ph, pl - low
            pdm = up if (up > down and up > 0) else 0.0
            mdm = down if (down > up and down > 0) else 0.0
            tr = max(high - low, abs(high - pc), abs(low - pc))
            trs, ps, ms = self._tr.update(tr), self._p.update(pdm), self._m.update(mdm)
            if not math.isnan(trs):
                plus = 100.0 * ps / trs if trs else NAN
                minus = 100.0 * ms / trs if trs else NAN
                total = plus + minus
                dx = 100.0 * abs(plus - minus) / (total if total != 0 else 1.0)
                self.value = {"plus_di": plus, "minus_di": minus, "adx": self._adx.update(dx)}
        self._prev = (high, low, close)
        return self.value


class Bollinger:
    def __init__(self, n: int = 20, mult: float = 2.0) -> None:
        self.n, self.mult = n, mult
        self._sma = Sma(n)
        self._w = Window(n)
        self.value: dict[str, float] = {}

    def update(self, close: float) -> dict[str, float]:
        mid = self._sma.update(close)
        if not self._w.push(close):
            return self.value
        m = 0.0
        for v in self._w.items:
            m += v
        m /= self.n
        var = 0.0
        for v in self._w.items:
            var += (v - m) ** 2
        sd = math.sqrt(var / self.n)
        upper, lower = mid + self.mult * sd, mid - self.mult * sd
        width = upper - lower
        self.value = {
            "mid": mid,
            "upper": upper,
            "lower": lower,
            "pct_b": (close - lower) / width if width > 0 else 0.5,
            "bandwidth": width / mid,
        }
        return self.value


class Stochastic:
    def __init__(self, k_period: int = 14, k_smooth: int = 3, d_period: int = 3) -> None:
        self._h, self._l = Window(k_period), Window(k_period)
        self._k = Sma(k_smooth) if k_smooth > 1 else None
        self._d = Sma(d_period)
        self.value: dict[str, float] = {}

    def update(self, high: float, low: float, close: float) -> dict[str, float]:
        full = self._h.push(high) & self._l.push(low)
        if not full:
            return self.value
        hh, ll = max(self._h.items), min(self._l.items)
        raw = 100.0 * (close - ll) / (hh - ll) if hh > ll else 50.0
        kk = self._k.update(raw) if self._k else raw
        self.value = {"k_raw": raw, "k": kk, "d": self._d.update(kk)}
        return self.value


class Donchian:
    """Channel of the PREVIOUS n bars: update returns the channel valid for the bar just passed in."""

    def __init__(self, n: int = 20) -> None:
        self._h, self._l = Window(n), Window(n)
        self.value: dict[str, float] = {}

    def update(self, high: float, low: float) -> dict[str, float]:
        if len(self._h.items) == self._h.n:
            hh, ll = max(self._h.items), min(self._l.items)
            self.value = {"upper": hh, "lower": ll, "mid": (hh + ll) / 2}
        self._h.push(high)
        self._l.push(low)
        return self.value


class Psar:
    """Same state machine as the batch kernel (TradingView ``ta.sar``)."""

    def __init__(self, start: float = 0.02, inc: float = 0.02, max_af: float = 0.2) -> None:
        self.start, self.inc, self.max_af = start, inc, max_af
        self._bars: list[tuple[float, float, float]] = []
        self._below = True
        self._ext = NAN
        self._result = NAN
        self._af = start
        self.value = NAN

    def update(self, high: float, low: float, close: float) -> float:
        self._bars.append((high, low, close))
        i = len(self._bars) - 1
        if i == 0:
            return NAN
        if i == 1:
            h0, l0, c0 = self._bars[0]
            self._below = close > c0
            self._ext = high if self._below else low
            self._result = l0 if self._below else h0
            self._af = self.start
        first = i == 1
        r = self._result + self._af * (self._ext - self._result)
        if self._below:
            if r > low:
                first, self._below = True, False
                r, self._ext, self._af = max(high, self._ext), low, self.start
        elif r < high:
            first, self._below = True, True
            r, self._ext, self._af = min(low, self._ext), high, self.start
        if not first:
            if self._below and high > self._ext:
                self._ext, self._af = high, min(self._af + self.inc, self.max_af)
            elif not self._below and low < self._ext:
                self._ext, self._af = low, min(self._af + self.inc, self.max_af)
        h1, l1, _ = self._bars[-2]
        if self._below:
            r = min(r, l1)
            if i > 1:
                r = min(r, self._bars[-3][1])
        else:
            r = max(r, h1)
            if i > 1:
                r = max(r, self._bars[-3][0])
        self._result = r
        del self._bars[:-3]
        self.value = r
        return r


@dataclass
class Obv:
    value: float = 0.0
    _prev: float = NAN

    def update(self, close: float, volume: float) -> float:
        if not math.isnan(self._prev):
            if close > self._prev:
                self.value += volume
            elif close < self._prev:
                self.value -= volume
        self._prev = close
        return self.value


@dataclass
class Vwap:
    _session: int | None = None
    _pv: float = 0.0
    _v: float = 0.0
    value: float = NAN

    def update(self, high: float, low: float, close: float, volume: float, session: int) -> float:
        if session != self._session:
            self._session, self._pv, self._v = session, 0.0, 0.0
        tp = (high + low + close) / 3
        self._pv += tp * volume
        self._v += volume
        self.value = self._pv / self._v if self._v > 0 else NAN
        return self.value
