"""In-memory stand-in for a ccxt async exchange (spot wallet or USDT-perpetual account).

Mimics: markets in TICK_SIZE precision, tickers, OHLCV, balances with coins locked by open orders,
market/limit/stop orders, reduce-only, netting perpetual positions with realised P&L, trades,
clientOrderId duplicates, and the Binance API-key permission endpoint. Raises real ccxt exceptions.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import ccxt.async_support as ccxt

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
FEE = 0.001


def _spot(base: str, price_tick: float, amount_step: float, min_amount: float) -> dict[str, Any]:
    return {
        "symbol": f"{base}/USDT", "base": base, "quote": "USDT", "settle": None, "type": "spot",
        "spot": True, "swap": False, "linear": None, "inverse": None, "contractSize": None, "active": True,
        "precision": {"price": price_tick, "amount": amount_step},
        "limits": {"amount": {"min": min_amount, "max": 9000.0}, "cost": {"min": 5.0, "max": None}, "leverage": {}},
        "maker": 0.001, "taker": 0.001,
    }  # fmt: skip


def _perp(base: str, price_tick: float, amount_step: float) -> dict[str, Any]:
    return {
        "symbol": f"{base}/USDT:USDT", "base": base, "quote": "USDT", "settle": "USDT", "type": "swap",
        "spot": False, "swap": True, "linear": True, "inverse": False, "contractSize": 1.0, "active": True,
        "precision": {"price": price_tick, "amount": amount_step},
        "limits": {"amount": {"min": amount_step, "max": 1000.0}, "cost": {"min": 5.0, "max": None},
                   "leverage": {"min": 1, "max": 125}},
        "maker": 0.0002, "taker": 0.0005,
    }  # fmt: skip


class FakeExchange:
    precisionMode = 4  # TICK_SIZE

    def __init__(
        self,
        *,
        exchange_id: str = "binance",
        usdt: float = 10_000.0,
        permissions: dict[str, Any] | None = None,
    ) -> None:
        self.id = exchange_id
        self.has: dict[str, Any] = {
            "fetchOpenOrders": True,
            "fetchClosedOrders": True,
            "fetchFundingHistory": False,
            "fetchOpenInterest": True,
            "watchTickers": False,
        }
        self.markets: dict[str, Any] = {}
        self._all = {
            "BTC/USDT": _spot("BTC", 0.01, 0.00001, 0.00001),
            "ETH/USDT": _spot("ETH", 0.01, 0.0001, 0.0001),
            "BTC/USDT:USDT": _perp("BTC", 0.1, 0.001),
            "USDC/USDT": _spot("USDC", 0.0001, 0.01, 1.0),
        }
        self.prices: dict[str, tuple[float, float]] = {
            "BTC/USDT": (60000.0, 60000.01),
            "ETH/USDT": (3000.0, 3000.01),
            "BTC/USDT:USDT": (60010.0, 60010.1),
            "USDC/USDT": (0.9999, 1.0001),
        }
        self.balance: dict[str, float] = {"USDT": usdt}
        self.positions: dict[str, dict[str, Any]] = {}
        self.orders: dict[str, dict[str, Any]] = {}
        self.trades: list[dict[str, Any]] = []
        self.ohlcv: dict[tuple[str, str], list[list[float]]] = {}
        self.permissions = permissions or {
            "enableWithdrawals": False,
            "enableSpotAndMarginTrading": True,
            "ipRestrict": True,
        }
        self.margin_calls: list[tuple[str, Any, str]] = []
        self.created: list[tuple[str, str, str, float, Any, dict[str, Any]]] = []
        self.fail: dict[str, list[Exception]] = {}
        self.funding_rate = 0.0001
        self.closed = False
        self._seq = 100

    # ---------------------------------------------------------------- helpers

    def _raise_if_queued(self, method: str) -> None:
        queue = self.fail.get(method)
        if queue:
            raise queue.pop(0)

    def _id(self) -> str:
        self._seq += 1
        return str(self._seq)

    def _is_perp(self, symbol: str) -> bool:
        return bool(self._all[symbol]["swap"])

    def _locked(self, ccy: str) -> float:
        locked = 0.0
        for o in self.orders.values():
            if o["status"] != "open" or self._is_perp(o["symbol"]):
                continue
            base = self._all[o["symbol"]]["base"]
            if o["side"] == "sell" and ccy == base:
                locked += o["remaining"]
            if o["side"] == "buy" and ccy == "USDT" and o["type"] == "limit":
                locked += o["remaining"] * o["price"]
        return locked

    # ---------------------------------------------------------------- public data

    async def load_markets(self) -> dict[str, Any]:
        self._raise_if_queued("load_markets")
        self.markets = dict(self._all)
        return self.markets

    async def close(self) -> None:
        self.closed = True

    async def fetch_ticker(self, symbol: str) -> dict[str, Any]:
        bid, ask = self.prices[symbol]
        return {"symbol": symbol, "bid": bid, "ask": ask, "last": (bid + ask) / 2, "timestamp": NOW_MS}

    async def fetch_order_book(self, symbol: str, limit: int = 5) -> dict[str, Any]:
        bid, ask = self.prices[symbol]
        return {"bids": [[bid, 1.0]], "asks": [[ask, 1.0]]}

    async def fetch_ohlcv(
        self, symbol: str, tf: str, since: int | None = None, limit: int = 1000
    ) -> list[list[float]]:
        self._raise_if_queued("fetch_ohlcv")
        rows = [r for r in self.ohlcv.get((symbol, tf), []) if since is None or r[0] >= since]
        return rows[: min(limit, 500)]  # like many exchanges: fewer rows per page than asked

    async def fetch_funding_rate(self, symbol: str) -> dict[str, Any]:
        return {
            "symbol": symbol,
            "fundingRate": self.funding_rate,
            "fundingTimestamp": NOW_MS + 4 * 3600_000,
            "interval": "8h",
        }

    async def fetch_funding_rate_history(self, symbol: str, since: int | None = None) -> list[dict[str, Any]]:
        return [
            {"timestamp": NOW_MS - 8 * 3600_000, "fundingRate": 0.0001},
            {"timestamp": NOW_MS, "fundingRate": -0.0002},
        ]

    async def fetch_open_interest(self, symbol: str) -> dict[str, Any]:
        return {"symbol": symbol, "openInterestAmount": 81234.5}

    # ---------------------------------------------------------------- account

    async def fetch_balance(self) -> dict[str, Any]:
        total = {k: v for k, v in self.balance.items() if v}
        used = {k: self._locked(k) for k in total}
        if any(self._is_perp(s) for s in self.positions):
            used["USDT"] = used.get("USDT", 0.0) + sum(
                p["contracts"] * p["entryPrice"] / 2 for p in self.positions.values()
            )
        free = {k: total[k] - used.get(k, 0.0) for k in total}
        return {"total": total, "used": used, "free": free}

    async def fetch_positions(self, symbols: list[str] | None = None) -> list[dict[str, Any]]:
        out = []
        for symbol, p in self.positions.items():
            bid, ask = self.prices[symbol]
            mark = bid if p["side"] == "long" else ask
            sign = 1 if p["side"] == "long" else -1
            out.append(
                {
                    **p,
                    "symbol": symbol,
                    "unrealizedPnl": (mark - p["entryPrice"]) * sign * p["contracts"],
                    "timestamp": NOW_MS,
                }
            )
        return out

    async def sapi_get_account_apirestrictions(self) -> dict[str, Any]:
        return self.permissions

    async def set_margin_mode(self, mode: str, symbol: str) -> dict[str, Any]:
        self.margin_calls.append(("margin", mode, symbol))
        return {}

    async def set_leverage(self, leverage: int, symbol: str) -> dict[str, Any]:
        self.margin_calls.append(("leverage", leverage, symbol))
        return {}

    # ---------------------------------------------------------------- orders

    async def create_order(
        self,
        symbol: str,
        type: str,
        side: str,
        amount: float,
        price: float | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        params = dict(params or {})
        self.created.append((symbol, type, side, amount, price, params))
        self._raise_if_queued("create_order")
        market = self._all[symbol]
        tag = params.get("clientOrderId")
        if tag and any(o.get("clientOrderId") == tag for o in self.orders.values()):
            raise ccxt.DuplicateOrderId(f"binance Duplicate order sent: {tag}")
        step = market["precision"]["amount"]
        if (
            amount < market["limits"]["amount"]["min"] - 1e-12
            or abs(round(amount / step) * step - amount) > 1e-9
        ):
            raise ccxt.InvalidOrder("binance Filter failure: LOT_SIZE")
        trigger = params.get("stopLossPrice") or params.get("takeProfitPrice") or params.get("triggerPrice")
        order = {
            "id": self._id(), "clientOrderId": tag, "symbol": symbol, "type": type, "side": side, "amount": amount,
            "remaining": amount, "filled": 0.0, "price": price, "average": None, "status": "open",
            "timestamp": NOW_MS, "triggerPrice": trigger, "reduceOnly": bool(params.get("reduceOnly")),
            "stopLoss": bool(params.get("stopLossPrice")),
        }  # fmt: skip
        if trigger or type == "limit":
            if not self._is_perp(symbol) and side == "sell":
                held = self.balance.get(market["base"], 0.0) - self._locked(market["base"])
                if held < amount - 1e-12:
                    raise ccxt.InsufficientFunds(
                        "binance Account has insufficient balance for requested action."
                    )
            self.orders[order["id"]] = order
            return dict(order)
        self._fill(order, self.prices[symbol][1] if side == "buy" else self.prices[symbol][0])
        self.orders[order["id"]] = order
        return dict(order)

    def _fill(self, order: dict[str, Any], price: float) -> None:
        symbol, side, amount = order["symbol"], order["side"], order["amount"]
        market = self._all[symbol]
        realized = 0.0
        if self._is_perp(symbol):
            p = self.positions.get(symbol)
            want = "long" if side == "buy" else "short"
            if order["reduceOnly"] and (p is None or p["side"] == want):
                raise ccxt.InvalidOrder("binance ReduceOnly Order is rejected.")
            if p is None or p["side"] == want:
                old = p or {"side": want, "contracts": 0.0, "entryPrice": price}
                total = old["contracts"] + amount
                old["entryPrice"] = (old["entryPrice"] * old["contracts"] + price * amount) / total
                old["contracts"] = round(total, 8)
                self.positions[symbol] = old
            else:
                closing = min(amount, p["contracts"])
                sign = 1 if p["side"] == "long" else -1
                realized = (price - p["entryPrice"]) * sign * closing
                p["contracts"] = round(p["contracts"] - closing, 8)
                if p["contracts"] <= 0:
                    del self.positions[symbol]
                    for o in self.orders.values():  # exchange cancels reduce-only orders of a closed position
                        if o["symbol"] == symbol and o["reduceOnly"] and o["status"] == "open":
                            o["status"] = "canceled"
                rest = amount - closing
                if rest > 0 and not order["reduceOnly"]:
                    self.positions[symbol] = {"side": want, "contracts": round(rest, 8), "entryPrice": price}
            self.balance["USDT"] += realized
        else:
            base = market["base"]
            if side == "buy":
                cost = amount * price
                if self.balance["USDT"] - self._locked("USDT") < cost:
                    raise ccxt.InsufficientFunds(
                        "binance Account has insufficient balance for requested action."
                    )
                self.balance["USDT"] -= cost
                self.balance[base] = round(self.balance.get(base, 0.0) + amount, 10)
            else:
                if self.balance.get(base, 0.0) < amount - 1e-12:
                    raise ccxt.InsufficientFunds(
                        "binance Account has insufficient balance for requested action."
                    )
                self.balance[base] = round(self.balance[base] - amount, 10)
                self.balance["USDT"] += amount * price
        fee = amount * price * FEE
        self.balance["USDT"] -= fee
        order.update(status="closed", filled=amount, remaining=0.0, average=price)
        self.trades.append(
            {"id": self._id(), "order": order["id"], "symbol": symbol, "side": side, "amount": amount, "price": price,
             "timestamp": NOW_MS, "fee": {"cost": fee, "currency": "USDT"}, "info": {"realizedPnl": str(realized)}}
        )  # fmt: skip

    async def fetch_order(self, order_id: str, symbol: str | None = None) -> dict[str, Any]:
        if order_id not in self.orders:
            raise ccxt.OrderNotFound(f"binance Order does not exist: {order_id}")
        return dict(self.orders[order_id])

    async def cancel_order(self, order_id: str, symbol: str | None = None) -> dict[str, Any]:
        o = self.orders.get(order_id)
        if o is None or o["status"] != "open":
            raise ccxt.OrderNotFound(f"binance Unknown order sent: {order_id}")
        o["status"] = "canceled"
        return dict(o)

    async def fetch_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        return [
            dict(o)
            for o in self.orders.values()
            if o["status"] == "open" and (symbol is None or o["symbol"] == symbol)
        ]

    async def fetch_closed_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        return [
            dict(o)
            for o in self.orders.values()
            if o["status"] == "closed" and (symbol is None or o["symbol"] == symbol)
        ]

    async def fetch_my_trades(
        self, symbol: str, since: int | None = None, limit: int | None = None
    ) -> list[dict[str, Any]]:
        return [
            dict(t)
            for t in self.trades
            if t["symbol"] == symbol and (since is None or t["timestamp"] >= since)
        ]

    # ---------------------------------------------------------------- test helpers

    def move_price(self, symbol: str, bid: float, spread: float = 0.01) -> None:
        """Set a new price and trigger resting limit/stop orders the way the exchange would."""
        self.prices[symbol] = (bid, bid + spread)
        for o in list(self.orders.values()):
            if o["status"] != "open" or o["symbol"] != symbol:
                continue
            ask = bid + spread
            t, p = o["triggerPrice"], o["price"]
            hit = False
            if t is not None:
                if o["stopLoss"]:
                    hit = bid <= t if o["side"] == "sell" else ask >= t
                else:
                    hit = bid >= t if o["side"] == "sell" else ask <= t
            elif o["type"] == "limit":
                hit = ask <= p if o["side"] == "buy" else bid >= p
            if hit:
                self._fill(o, (t or p) if t or o["type"] == "limit" else bid)
