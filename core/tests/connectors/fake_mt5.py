"""A small in-memory stand-in for the MetaTrader5 package, so the MT5 connector is testable anywhere.

It mimics the parts the connector uses: server-time timestamps, symbol/tick/account info, order_send
for market/pending/SL-TP/modify/remove, positions (hedging or netting), orders and deal history.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from typing import Any

from app.connectors.mt5 import mapping as m

SERVER_OFFSET = timedelta(hours=2)  # New York close convention in winter
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)  # Tuesday


def server_epoch(utc: datetime) -> int:
    return int((utc + SERVER_OFFSET).timestamp())


def eurusd_info(**kw: Any) -> NS:
    base = dict(
        name="EURUSD", visible=True, digits=5, point=0.00001, trade_tick_size=0.00001, trade_tick_value=1.0,
        trade_contract_size=100000.0, volume_min=0.01, volume_max=100.0, volume_step=0.01, trade_stops_level=0,
        swap_mode=m.SWAP_MODE_POINTS, swap_long=-7.5, swap_short=2.1, swap_rollover3days=3,
        filling_mode=3, trade_mode=4, currency_base="EUR", currency_profit="USD", currency_margin="EUR",
        path="Forex\\Majors\\EURUSD", trade_calc_mode=0,
    )  # fmt: skip
    base.update(kw)
    return NS(**base)


def gold_info(**kw: Any) -> NS:
    base = dict(
        name="XAUUSDm", visible=True, digits=2, point=0.01, trade_tick_size=0.01, trade_tick_value=1.0,
        trade_contract_size=100.0, volume_min=0.01, volume_max=50.0, volume_step=0.01, trade_stops_level=50,
        swap_mode=m.SWAP_MODE_CURRENCY_DEPOSIT, swap_long=-45.0, swap_short=20.0, swap_rollover3days=3,
        filling_mode=2, trade_mode=4, currency_base="XAU", currency_profit="USD", currency_margin="XAU",
        path="Metals\\XAUUSDm", trade_calc_mode=2,
    )  # fmt: skip
    base.update(kw)
    return NS(**base)


class FakeMt5:
    def __init__(
        self,
        *,
        hedging: bool = True,
        trade_mode: int = m.ACCOUNT_TRADE_MODE_DEMO,
        currency: str = "USD",
        logged_in: bool = True,
        algo_trading: bool = True,
        leverage: int = 100,
        now: datetime = NOW,
    ) -> None:
        self.now = now
        self.logged_in = logged_in
        self.algo_trading = algo_trading
        self.initialized = False
        self.account = NS(
            login=12345678, server="Fake-Demo", name="Test", currency=currency, trade_mode=trade_mode,
            margin_mode=m.ACCOUNT_MARGIN_MODE_HEDGING if hedging else m.ACCOUNT_MARGIN_MODE_NETTING,
            leverage=leverage, balance=10_000.0, equity=10_000.0, margin=0.0, trade_allowed=True,
            trade_expert=True,
        )  # fmt: skip
        self.symbols: dict[str, NS] = {"EURUSD": eurusd_info(), "XAUUSDm": gold_info()}
        self.prices: dict[str, tuple[float, float]] = {
            "EURUSD": (1.08000, 1.08012),
            "XAUUSDm": (2412.30, 2412.55),
        }
        self.rates: dict[tuple[str, int], list[dict[str, float]]] = {}
        self.positions: dict[int, NS] = {}
        self.orders: dict[int, NS] = {}
        self.deals: list[NS] = []
        self.old_orders: list[NS] = []
        self.requests: list[dict[str, Any]] = []
        self.checked: list[dict[str, Any]] = []
        self.check_code = 0  # what order_check answers (0 = fine)
        self.forced: list[Any] = []  # queued order_send results (retcode int, or None for "no answer")
        self.error = (1, "Success")
        self._ticket = 1000

    # ---------------------------------------------------------------- session

    def initialize(self, **kwargs: Any) -> bool:
        if not self.logged_in:
            self.error = (m.ERR_AUTH_FAILED, "Terminal: Authorization failed")
            return False
        self.initialized = True
        return True

    def shutdown(self) -> None:
        self.initialized = False

    def last_error(self) -> tuple[int, str]:
        return self.error

    def account_info(self) -> NS | None:
        return self.account if self.logged_in else None

    def terminal_info(self) -> NS:
        return NS(connected=True, trade_allowed=self.algo_trading, build=5000, company="Fake")

    # ---------------------------------------------------------------- symbols and prices

    def symbols_get(self) -> tuple[NS, ...]:
        return tuple(self.symbols.values())

    def symbol_info(self, name: str) -> NS | None:
        return self.symbols.get(name)

    def symbol_select(self, name: str, enable: bool) -> bool:
        return name in self.symbols

    def symbol_info_tick(self, name: str) -> NS | None:
        if name not in self.prices:
            return None
        bid, ask = self.prices[name]
        t = server_epoch(self.now)
        return NS(bid=bid, ask=ask, time=t, time_msc=t * 1000)

    def copy_ticks_from(self, name: str, start: datetime, count: int, flags: int) -> list[dict[str, float]]:
        rows = getattr(self, "ticks", {}).get(name, [])
        return [r for r in rows if r["time_msc"] >= start.timestamp() * 1000][:count]

    def order_calc_margin(self, kind: int, name: str, volume: float, price: float) -> float:
        info = self.symbols[name]
        notional = price * info.trade_tick_value / info.trade_tick_size * volume
        return notional / self.account.leverage

    def order_calc_profit(self, kind: int, name: str, volume: float, opened: float, closed: float) -> float:
        info = self.symbols[name]
        value = getattr(info, "true_tick_value", info.trade_tick_value)
        return round((closed - opened) / info.trade_tick_size * value * volume, 2)

    def copy_rates_range(self, name: str, tf: int, start: datetime, end: datetime) -> list[dict[str, float]]:
        s, e = start.timestamp(), end.timestamp()
        return [r for r in self.rates.get((name, tf), []) if s <= r["time"] <= e]

    def copy_rates_from_pos(self, name: str, tf: int, pos: int, count: int) -> list[dict[str, float]]:
        rows = self.rates.get((name, tf), [])
        return rows[-count:]

    # ---------------------------------------------------------------- book

    def positions_get(self, symbol: str | None = None, ticket: int | None = None) -> tuple[NS, ...]:
        return tuple(
            p
            for p in self.positions.values()
            if (symbol is None or p.symbol == symbol) and (ticket is None or p.ticket == ticket)
        )

    def orders_get(self, symbol: str | None = None, ticket: int | None = None) -> tuple[NS, ...]:
        return tuple(
            o
            for o in self.orders.values()
            if (symbol is None or o.symbol == symbol) and (ticket is None or o.ticket == ticket)
        )

    def history_deals_get(
        self, *args: Any, ticket: int | None = None, position: int | None = None
    ) -> tuple[NS, ...]:
        out = self.deals
        if ticket is not None:
            out = [d for d in out if d.ticket == ticket]
        if position is not None:
            out = [d for d in out if d.position_id == position]
        if len(args) == 2:
            if args[1].year > 2037:  # real MT5 silently returns nothing past its 32-bit time limit
                return ()
            s, e = args[0].timestamp(), args[1].timestamp()
            out = [d for d in out if s <= d.time <= e]
        return tuple(out)

    def history_orders_get(self, *args: Any) -> tuple[NS, ...]:
        return tuple(self.old_orders)

    # ---------------------------------------------------------------- trading

    def _next(self) -> int:
        self._ticket += 1
        return self._ticket

    def _result(self, retcode: int, **kw: Any) -> NS:
        base = dict(retcode=retcode, order=0, deal=0, price=0.0, volume=0.0, comment="")
        base.update(kw)
        return NS(**base)

    def order_send(self, req: dict[str, Any]) -> NS | None:
        self.requests.append(dict(req))
        if self.forced:
            forced = self.forced.pop(0)
            if forced is None:
                self.error = (-10004, "No IPC connection")
                return None
            if isinstance(forced, tuple):  # (retcode, execute anyway?)
                code, execute = forced
                if execute:
                    self._dispatch(req)
                return self._result(code)
            return self._result(forced, comment="forced")
        if not self.algo_trading:
            return self._result(10027, comment="AutoTrading disabled by client")
        return self._dispatch(req)

    def order_check(self, req: dict[str, Any]) -> NS:
        """Only answers; it never changes anything (as the real one)."""
        self.checked.append(dict(req))
        info = self.symbols[req["symbol"]]
        if not self._volume_ok(info, req["volume"]):
            return self._result(10014)
        if self.check_code:
            return self._result(self.check_code)
        return NS(retcode=0, comment="Done")

    def _dispatch(self, req: dict[str, Any]) -> NS:
        action = req["action"]
        if action == m.TRADE_ACTION_DEAL:
            return self._deal(req)
        if action == m.TRADE_ACTION_PENDING:
            return self._pending(req)
        if action == m.TRADE_ACTION_SLTP:
            p = self.positions.get(req["position"])
            if p is None:
                return self._result(10036)
            if (p.sl, p.tp) == (req["sl"], req["tp"]):
                return self._result(m.RETCODE_NO_CHANGES)
            p.sl, p.tp = req["sl"], req["tp"]
            return self._result(m.RETCODE_DONE)
        if action == m.TRADE_ACTION_MODIFY:
            o = self.orders.get(req["order"])
            if o is None:
                return self._result(10013)
            o.sl, o.tp, o.price_open = req["sl"], req["tp"], req["price"]
            return self._result(m.RETCODE_DONE, order=o.ticket)
        if action == m.TRADE_ACTION_REMOVE:
            if self.orders.pop(req["order"], None) is None:
                return self._result(10013)
            return self._result(m.RETCODE_DONE, order=req["order"])
        return self._result(10013)

    def _volume_ok(self, info: NS, vol: float) -> bool:
        steps = round(vol / info.volume_step, 6)
        return info.volume_min <= vol <= info.volume_max and abs(steps - round(steps)) < 1e-6

    def _stops_ok(self, info: NS, is_buy: bool, ref: float, sl: float, tp: float) -> bool:
        gap = info.trade_stops_level * info.point
        if is_buy:
            return (not sl or sl <= ref - gap) and (not tp or tp >= ref + gap)
        return (not sl or sl >= ref + gap) and (not tp or tp <= ref - gap)

    def _record(self, symbol: str, kind: int, entry: int, vol: float, price: float, pos: int, order: int,
                profit: float = 0.0, comment: str = "", reason: int = 3) -> int:  # fmt: skip
        ticket = self._next()
        t = server_epoch(self.now)
        self.deals.append(
            NS(
                ticket=ticket,
                order=order,
                position_id=pos,
                symbol=symbol,
                type=kind,
                entry=entry,
                volume=vol,
                price=price,
                profit=profit,
                commission=0.0,
                swap=0.0,
                fee=0.0,
                reason=reason,
                time=t,
                time_msc=t * 1000,
                comment=comment,
                magic=0,
            )
        )
        return ticket

    def _close_part(self, p: NS, vol: float, price: float, order: int, comment: str) -> int:
        info = self.symbols[p.symbol]
        sign = 1 if p.type == m.POSITION_TYPE_BUY else -1
        profit = round((price - p.price_open) * sign * info.trade_tick_value / info.trade_tick_size * vol, 2)
        self.account.balance += profit
        kind = m.DEAL_TYPE_SELL if p.type == m.POSITION_TYPE_BUY else m.DEAL_TYPE_BUY
        deal = self._record(p.symbol, kind, m.DEAL_ENTRY_OUT, vol, price, p.ticket, order, profit, comment)
        p.volume = round(p.volume - vol, 8)
        if p.volume <= 1e-9:
            del self.positions[p.ticket]
        return deal

    def _deal(self, req: dict[str, Any]) -> NS:
        info = self.symbols.get(req["symbol"])
        if info is None:
            return self._result(10013)
        vol = req["volume"]
        if not self._volume_ok(info, vol):
            return self._result(10014)
        bid, ask = self.prices[info.name]
        is_buy = req["type"] == m.ORDER_TYPE_BUY
        price = ask if is_buy else bid
        order = self._next()
        if "position" in req:  # close (part of) a position
            p = self.positions.get(req["position"])
            if p is None:
                return self._result(10036)
            if vol > p.volume + 1e-9:
                return self._result(10038)
            deal = self._close_part(p, vol, price, order, req.get("comment", ""))
            return self._result(m.RETCODE_DONE, order=order, deal=deal, price=price, volume=vol)
        if not self._stops_ok(info, is_buy, bid if is_buy else ask, req.get("sl", 0.0), req.get("tp", 0.0)):
            return self._result(10016)
        pos_type = m.POSITION_TYPE_BUY if is_buy else 1
        existing = next((p for p in self.positions.values() if p.symbol == info.name), None)
        if self.account.margin_mode == m.ACCOUNT_MARGIN_MODE_NETTING and existing is not None:
            if existing.type == pos_type:
                total = existing.volume + vol
                existing.price_open = (existing.price_open * existing.volume + price * vol) / total
                existing.volume = round(total, 8)
                deal = self._record(
                    info.name, req["type"], m.DEAL_ENTRY_IN, vol, price, existing.ticket, order
                )
            else:
                deal = self._close_part(
                    existing, min(vol, existing.volume), price, order, req.get("comment", "")
                )
            return self._result(m.RETCODE_DONE, order=order, deal=deal, price=price, volume=vol)
        t = server_epoch(self.now)
        self.positions[order] = NS(
            ticket=order, identifier=order, symbol=info.name, type=pos_type, volume=vol, price_open=price, time=t, time_msc=t * 1000,
            sl=req.get("sl", 0.0), tp=req.get("tp", 0.0), swap=0.0, profit=0.0, comment=req.get("comment", ""),
            magic=req.get("magic", 0),
        )  # fmt: skip
        deal = self._record(info.name, req["type"], m.DEAL_ENTRY_IN, vol, price, order, order,
                            comment=req.get("comment", ""))  # fmt: skip
        return self._result(m.RETCODE_DONE, order=order, deal=deal, price=price, volume=vol)

    def _pending(self, req: dict[str, Any]) -> NS:
        info = self.symbols.get(req["symbol"])
        if info is None or not self._volume_ok(info, req["volume"]):
            return self._result(10014)
        ticket = self._next()
        t = server_epoch(self.now)
        self.orders[ticket] = NS(
            ticket=ticket, symbol=info.name, type=req["type"], volume_initial=req["volume"],
            volume_current=req["volume"], price_open=req["price"], sl=req.get("sl", 0.0), tp=req.get("tp", 0.0),
            time_setup=t, time_setup_msc=t * 1000, time_expiration=req.get("expiration", 0),
            type_time=req.get("type_time", 0), comment=req.get("comment", ""), magic=req.get("magic", 0),
        )  # fmt: skip
        return self._result(m.RETCODE_PLACED, order=ticket)

    # ---------------------------------------------------------------- test helpers

    def hit_stop(self, ticket: int) -> None:
        """Simulate the broker closing a position at its stop loss (server side)."""
        p = self.positions[ticket]
        self._close_part(p, p.volume, p.sl, self._next(), "[sl]")
        self.deals[-1].reason = m.DEAL_REASON_SL
