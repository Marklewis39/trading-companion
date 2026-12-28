"""Pure conversions between MetaTrader 5 structures and the domain model.

No MetaTrader5 import here: the constants below mirror the package's values (checked against
MetaTrader5 5.0.62xx) so mapping can be unit-tested on any machine.
"""

from __future__ import annotations

import hashlib
import logging
from collections import defaultdict
from decimal import Decimal
from typing import Any

from app.copytrade.models import CashFlow, TraderTrade
from app.domain import (
    AssetClass,
    CloseReason,
    Deal,
    DealKind,
    ErrorCode,
    Order,
    OrderStatus,
    OrderType,
    Position,
    Side,
    SwapMode,
    SymbolSpec,
    Timeframe,
    TradingHours,
    canonical_symbol,
)

from .server_time import ServerClock

log = logging.getLogger(__name__)

# --- MetaTrader5 constants -------------------------------------------------------------------
ACCOUNT_TRADE_MODE_DEMO, ACCOUNT_TRADE_MODE_CONTEST, ACCOUNT_TRADE_MODE_REAL = 0, 1, 2
ACCOUNT_MARGIN_MODE_NETTING, ACCOUNT_MARGIN_MODE_EXCHANGE, ACCOUNT_MARGIN_MODE_HEDGING = 0, 1, 2
ORDER_TYPE_BUY, ORDER_TYPE_SELL = 0, 1
ORDER_TYPE_BUY_LIMIT, ORDER_TYPE_SELL_LIMIT, ORDER_TYPE_BUY_STOP, ORDER_TYPE_SELL_STOP = 2, 3, 4, 5
POSITION_TYPE_BUY = 0
TRADE_ACTION_DEAL, TRADE_ACTION_PENDING, TRADE_ACTION_SLTP = 1, 5, 6
TRADE_ACTION_MODIFY, TRADE_ACTION_REMOVE = 7, 8
ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2
SYMBOL_FILLING_FOK, SYMBOL_FILLING_IOC = 1, 2
ORDER_TIME_GTC, ORDER_TIME_SPECIFIED = 0, 2
SYMBOL_TRADE_MODE_DISABLED, SYMBOL_TRADE_MODE_LONGONLY = 0, 1
SYMBOL_TRADE_MODE_SHORTONLY, SYMBOL_TRADE_MODE_CLOSEONLY = 2, 3
SYMBOL_CALC_MODE_FOREX, SYMBOL_CALC_MODE_CFDINDEX, SYMBOL_CALC_MODE_FOREX_NO_LEVERAGE = 0, 3, 5
SYMBOL_CALC_MODE_EXCH_STOCKS, SYMBOL_CALC_MODE_EXCH_STOCKS_MOEX = 32, 38
SWAP_MODE_DISABLED, SWAP_MODE_POINTS, SWAP_MODE_CURRENCY_SYMBOL, SWAP_MODE_CURRENCY_MARGIN = 0, 1, 2, 3
SWAP_MODE_CURRENCY_DEPOSIT, SWAP_MODE_INTEREST_CURRENT, SWAP_MODE_INTEREST_OPEN = 4, 5, 6
DEAL_TYPE_BUY, DEAL_TYPE_SELL = 0, 1
DEAL_TYPES_COMMISSION = {7, 8, 9, 10, 11}
DEAL_ENTRY_IN, DEAL_ENTRY_OUT, DEAL_ENTRY_INOUT, DEAL_ENTRY_OUT_BY = 0, 1, 2, 3
DEAL_REASON_SL, DEAL_REASON_TP, DEAL_REASON_SO = 4, 5, 6
RETCODE_PLACED, RETCODE_DONE, RETCODE_DONE_PARTIAL = 10008, 10009, 10010
RETCODE_TIMEOUT, RETCODE_NO_CHANGES, RETCODE_CONNECTION = 10012, 10025, 10031
RETCODES_OK = {RETCODE_PLACED, RETCODE_DONE, RETCODE_DONE_PARTIAL}
ERR_AUTH_FAILED = -6

TIMEFRAMES: dict[Timeframe, int] = {
    Timeframe.M1: 1,
    Timeframe.M5: 5,
    Timeframe.M15: 15,
    Timeframe.M30: 30,
    Timeframe.H1: 16385,
    Timeframe.H4: 16388,
    Timeframe.D1: 16408,
    Timeframe.W1: 32769,
}

ALGO_TRADING_OFF = (
    "Algo Trading is switched off in MetaTrader 5. Click the 'Algo Trading' button in the MT5 toolbar "
    "so it turns green, then try again."
)

_RETCODES: dict[int, tuple[ErrorCode, str]] = {
    10004: (
        ErrorCode.PRICE_CHANGED,
        "The broker requoted: the price moved. Check the new price and try again.",
    ),
    10006: (ErrorCode.INVALID_ORDER, "The broker rejected the order."),
    10007: (ErrorCode.INVALID_ORDER, "The order was cancelled."),
    10011: (ErrorCode.UNKNOWN, "The broker reported a processing error."),
    10012: (ErrorCode.CONNECTION_LOST, "The request timed out."),
    10013: (ErrorCode.INVALID_ORDER, "The broker says the request is invalid."),
    10014: (ErrorCode.INVALID_VOLUME, "This lot size is not allowed for the symbol."),
    10015: (ErrorCode.PRICE_CHANGED, "The order price is invalid."),
    10016: (
        ErrorCode.INVALID_STOPS,
        "Stop loss or take profit is too close to the price or on the wrong side.",
    ),
    10017: (ErrorCode.PERMISSION_DENIED, "Trading is disabled for this account or symbol."),
    10018: (ErrorCode.MARKET_CLOSED, "The market is closed."),
    10019: (ErrorCode.INSUFFICIENT_MARGIN, "Not enough free margin for this size."),
    10020: (ErrorCode.PRICE_CHANGED, "Prices changed."),
    10021: (ErrorCode.PRICE_CHANGED, "No prices are available right now."),
    10022: (ErrorCode.INVALID_ORDER, "The expiry time is invalid."),
    10024: (ErrorCode.RATE_LIMITED, "Too many requests; slow down."),
    10026: (ErrorCode.PERMISSION_DENIED, "The broker's server has disabled automated trading."),
    10027: (ErrorCode.PERMISSION_DENIED, ALGO_TRADING_OFF),
    10028: (ErrorCode.INVALID_ORDER, "The order is locked while being processed."),
    10029: (ErrorCode.INVALID_STOPS, "The price is too close: the order or position is frozen."),
    10030: (ErrorCode.INVALID_ORDER, "The broker does not support this fill type."),
    10031: (ErrorCode.CONNECTION_LOST, "No connection to the trade server."),
    10032: (ErrorCode.PERMISSION_DENIED, "This operation is only allowed on real accounts."),
    10033: (ErrorCode.INVALID_ORDER, "The limit on pending orders has been reached."),
    10034: (ErrorCode.INVALID_VOLUME, "The volume limit for this symbol has been reached."),
    10035: (ErrorCode.INVALID_ORDER, "Invalid or prohibited order type."),
    10036: (ErrorCode.NOT_FOUND, "The position is already closed."),
    10038: (ErrorCode.INVALID_VOLUME, "The close volume is larger than the position."),
    10039: (ErrorCode.INVALID_ORDER, "A close order already exists for this position."),
    10040: (ErrorCode.INVALID_ORDER, "The limit on open positions has been reached."),
    10041: (ErrorCode.INVALID_ORDER, "The pending order activation was rejected."),
    10042: (ErrorCode.PERMISSION_DENIED, "Only buy (long) positions are allowed on this symbol."),
    10043: (ErrorCode.PERMISSION_DENIED, "Only sell (short) positions are allowed on this symbol."),
    10044: (ErrorCode.PERMISSION_DENIED, "This symbol is close-only at the broker."),
    10045: (ErrorCode.INVALID_ORDER, "FIFO rule: close the oldest position first."),
}

_CENT = {"USC": "USD", "EUC": "EUR", "GBC": "GBP", "USX": "USD"}
_METALS = {"XAU", "XAG", "XPT", "XPD"}
_COINS = {
    "BTC", "ETH", "LTC", "XRP", "BCH", "ADA", "DOT", "SOL", "DOGE", "BNB", "LINK", "XLM", "EOS", "TRX",
    "AVAX", "MATIC", "UNI", "SHIB", "TON", "XMR", "ETC", "ATOM", "NEAR", "APT", "ARB", "PEPE",
}  # fmt: skip
_ENERGY = {"USOIL", "UKOIL", "XNGUSD", "NGAS", "NATGAS"}


def retcode_error(retcode: int, broker_comment: str = "") -> tuple[ErrorCode, str]:
    code, message = _RETCODES.get(retcode, (ErrorCode.UNKNOWN, f"MetaTrader returned code {retcode}."))
    if broker_comment and broker_comment not in message:
        message = f"{message} (broker: {broker_comment})"
    return code, message


def dec(x: float, digits: int) -> Decimal:
    return Decimal(repr(round(float(x), digits)))


def lots(x: float) -> Decimal:
    return Decimal(repr(round(float(x), 8)))


def money(x: float, divisor: int) -> Decimal:
    value = Decimal(repr(round(float(x), 2)))
    return value / divisor if divisor != 1 else value


def detect_money(currency: str, server: str = "", name: str = "") -> tuple[str, int]:
    """(real currency, divisor). Cent accounts report USC/EUC: 100 USC = 1 USD."""
    ccy = currency.upper()
    if ccy in _CENT:
        return _CENT[ccy], 100
    if "cent" in server.lower() or "cent" in name.lower():
        return ccy, 100
    return ccy, 1


def order_tag(client_order_id: str) -> str:
    """Short, deterministic MT5 comment ("tc" + 20 hex) used to find an order again after a timeout."""
    return "tc" + hashlib.blake2b(client_order_id.encode(), digest_size=10).hexdigest()


def tag_matches(comment: str, tag: str) -> bool:
    """Brokers may truncate comments; accept a prefix of at least 12 characters."""
    return bool(comment) and (comment == tag or (len(comment) >= 12 and tag.startswith(comment)))


def filling_mode(symbol_filling: int, *, pending: bool) -> int:
    if pending:
        return ORDER_FILLING_RETURN
    if symbol_filling & SYMBOL_FILLING_FOK:
        return ORDER_FILLING_FOK
    if symbol_filling & SYMBOL_FILLING_IOC:
        return ORDER_FILLING_IOC
    return ORDER_FILLING_RETURN


def classify(info: Any) -> AssetClass:
    path = str(getattr(info, "path", "") or "").lower()
    base = str(getattr(info, "currency_base", "") or "").upper()
    calc = int(getattr(info, "trade_calc_mode", -1))
    canon = canonical_symbol(str(info.name))
    if base in _METALS or canon[:3] in _METALS or "metal" in path:
        return AssetClass.METAL
    if base in _COINS or canon[:3] in _COINS or "crypto" in path:
        return AssetClass.CRYPTO_CFD
    if canon in _ENERGY or any(k in path for k in ("energ", "oil", "commodit")):
        return AssetClass.ENERGY
    if (
        calc in (SYMBOL_CALC_MODE_FOREX, SYMBOL_CALC_MODE_FOREX_NO_LEVERAGE)
        or "forex" in path
        or "fx" in path
    ):
        return AssetClass.FX
    if calc in (SYMBOL_CALC_MODE_EXCH_STOCKS, SYMBOL_CALC_MODE_EXCH_STOCKS_MOEX) or any(
        k in path for k in ("stock", "share", "equit")
    ):
        return AssetClass.STOCK
    return AssetClass.INDEX


def _swap(
    info: Any, account_ccy: str, money_divisor: int, price: float | None, tick_value: float
) -> tuple[SwapMode, Decimal]:
    """How the overnight fee is stated, and what to multiply it by to get points or account money per lot per night."""
    mode = int(getattr(info, "swap_mode", SWAP_MODE_DISABLED))
    if mode == SWAP_MODE_POINTS:
        return SwapMode.POINTS, Decimal(1)
    if mode == SWAP_MODE_CURRENCY_DEPOSIT:
        return SwapMode.MONEY, Decimal(1) / money_divisor
    size = float(info.trade_tick_size or info.point)
    per_unit = tick_value / money_divisor / size  # account money when the price of one lot moves by 1.0
    factor: float | None = None
    if mode in (SWAP_MODE_CURRENCY_SYMBOL, SWAP_MODE_CURRENCY_MARGIN):
        field = "currency_base" if mode == SWAP_MODE_CURRENCY_SYMBOL else "currency_margin"
        ccy = str(getattr(info, field, "") or "")
        if ccy == account_ccy:
            factor = 1.0
        elif ccy and ccy == str(getattr(info, "currency_profit", "") or ""):
            factor = per_unit / float(info.trade_contract_size)
        elif ccy and ccy == str(getattr(info, "currency_base", "") or "") and price:
            factor = per_unit * float(price) / float(info.trade_contract_size)
    elif mode in (SWAP_MODE_INTEREST_CURRENT, SWAP_MODE_INTEREST_OPEN) and price:
        factor = (
            per_unit * float(price) / 100 / 360
        )  # yearly percentage of the position, on a 360-day bank year
    if factor is not None:
        return SwapMode.MONEY, Decimal(repr(factor))
    if mode != SWAP_MODE_DISABLED and any(getattr(info, k, 0) for k in ("swap_long", "swap_short")):
        log.warning("%s: overnight fee type %s is not supported, so its cost is not counted", info.name, mode)
    return SwapMode.NONE, Decimal(1)


CHECK_LOTS = (
    1000.0  # only a calculation, never an order: large, because MetaTrader rounds the answer to cents
)


def checked_tick_value(info: Any, move: float, profit: float | None) -> float | None:
    """The tick value MetaTrader's own calculator implies, when the reported one disagrees; otherwise None.

    Some brokers leave it in the instrument's currency or simply wrong (HFM: GER40 7% low, USA500 ten times high),
    which makes trades risk more or less than the plan says. ``profit`` is for ``CHECK_LOTS`` lots over ``move``."""
    reported = float(info.trade_tick_value or getattr(info, "trade_tick_value_profit", 0) or 0)
    if not profit or profit < 1 or move <= 0:  # no answer, or lost in rounding to cents
        return None
    implied = profit / CHECK_LOTS / move * float(info.trade_tick_size or info.point)
    if reported > 0 and abs(implied / reported - 1) <= 0.02:
        return None
    log.warning("%s: broker reports tick value %s but its own profit calculation gives %.6g; using that",
                info.name, reported, implied)  # fmt: skip
    return implied


def symbol_spec(
    info: Any,
    *,
    account_ccy: str,
    money_divisor: int = 1,
    margin_one_lot: float | None = None,
    price: float | None = None,
    leverage: int = 0,
    tick_value: float | None = None,
) -> SymbolSpec:
    """Build a SymbolSpec. ``tick_value`` is converted to the REAL account currency (cent → /100)."""
    digits = int(info.digits)
    raw_tick_size = float(info.trade_tick_size or info.point)
    raw_tick_value = tick_value or float(
        info.trade_tick_value or getattr(info, "trade_tick_value_profit", 0) or 0
    )
    if raw_tick_size <= 0 or raw_tick_value <= 0:
        raise ValueError(f"{info.name}: tick size/value not available (no quotes yet?)")
    asset = classify(info)

    rate: float | None = None
    if margin_one_lot and price:
        notional = float(price) * raw_tick_value / raw_tick_size  # 1 lot, account currency
        if notional > 0:
            rate = margin_one_lot / notional
    if rate is None or not 0 < rate <= 1:
        rate = 1 / leverage if leverage > 0 else 1.0
    rate = min(max(rate, 1e-5), 1.0)

    swap_mode, swap_factor = _swap(info, account_ccy, money_divisor, price, raw_tick_value)

    base = str(getattr(info, "currency_base", "") or "") or canonical_symbol(str(info.name))[:3]
    quote = str(getattr(info, "currency_profit", "") or "") or account_ccy
    return SymbolSpec(
        symbol=str(info.name),
        asset_class=asset,
        base=base,
        quote=quote,
        tick_value_ccy=account_ccy,
        digits=digits,
        tick_size=Decimal(repr(raw_tick_size)),
        tick_value=Decimal(repr(raw_tick_value)) / money_divisor,
        contract_size=Decimal(repr(float(info.trade_contract_size))),
        lot_min=lots(info.volume_min),
        lot_max=lots(info.volume_max),
        lot_step=lots(info.volume_step),
        margin_rate=Decimal(repr(round(rate, 6))),
        stops_level_points=int(getattr(info, "trade_stops_level", 0) or 0),
        freeze_level_points=int(getattr(info, "trade_freeze_level", 0) or 0),
        swap_mode=swap_mode,
        swap_long=Decimal(repr(float(getattr(info, "swap_long", 0.0)))) * swap_factor,
        swap_short=Decimal(repr(float(getattr(info, "swap_short", 0.0)))) * swap_factor,
        swap_triple_weekday=(int(getattr(info, "swap_rollover3days", 3)) - 1) % 7,  # MQL: 0 = Sunday
        trading_hours=TradingHours.ALWAYS if asset is AssetClass.CRYPTO_CFD else TradingHours.FX_WEEK,
        tradable=int(getattr(info, "trade_mode", 4))
        not in (SYMBOL_TRADE_MODE_DISABLED, SYMBOL_TRADE_MODE_CLOSEONLY),
    )


def _time(obj: Any, clock: ServerClock, field: str = "time") -> Any:
    msc = getattr(obj, f"{field}_msc", 0)
    return clock.to_utc(msc / 1000 if msc else float(getattr(obj, field)))


def position_from(
    p: Any, clock: ServerClock, digits: int, divisor: int, client_order_id: str = ""
) -> Position:
    return Position(
        id=str(p.ticket),
        symbol=str(p.symbol),
        side=Side.BUY if int(p.type) == POSITION_TYPE_BUY else Side.SELL,
        lots=lots(p.volume),
        open_price=dec(p.price_open, digits),
        open_time=_time(p, clock),
        stop_loss=dec(p.sl, digits) if p.sl else None,
        take_profit=dec(p.tp, digits) if p.tp else None,
        swap=money(p.swap, divisor),
        client_order_id=client_order_id or str(getattr(p, "comment", "") or ""),
        origin="app" if client_order_id else "mt5",
    )


_PENDING = {
    ORDER_TYPE_BUY_LIMIT: (Side.BUY, OrderType.LIMIT),
    ORDER_TYPE_SELL_LIMIT: (Side.SELL, OrderType.LIMIT),
    ORDER_TYPE_BUY_STOP: (Side.BUY, OrderType.STOP),
    ORDER_TYPE_SELL_STOP: (Side.SELL, OrderType.STOP),
}


def pending_type(side: Side, kind: OrderType) -> int:
    return next(k for k, v in _PENDING.items() if v == (side, kind))


def order_from(o: Any, clock: ServerClock, digits: int, client_order_id: str = "") -> Order | None:
    kind = _PENDING.get(int(o.type))
    if kind is None:
        return None  # stop-limit and close-by orders are not used by the app
    expiry = int(getattr(o, "time_expiration", 0) or 0)
    return Order(
        id=str(o.ticket),
        client_order_id=client_order_id or str(getattr(o, "comment", "") or ""),
        symbol=str(o.symbol),
        side=kind[0],
        type=kind[1],
        lots=lots(o.volume_current or o.volume_initial),
        price=dec(o.price_open, digits),
        stop_loss=dec(o.sl, digits) if o.sl else None,
        take_profit=dec(o.tp, digits) if o.tp else None,
        status=OrderStatus.WORKING,
        created_at=_time(o, clock, "time_setup"),
        expires_at=clock.to_utc(expiry) if expiry else None,
        origin="app" if client_order_id else "mt5",
    )


_REASONS = {
    DEAL_REASON_SL: CloseReason.STOP_LOSS,
    DEAL_REASON_TP: CloseReason.TAKE_PROFIT,
    DEAL_REASON_SO: CloseReason.STOP_OUT,
}


def track_record(
    deals: Any, orders: Any, positions: Any, clock: ServerClock, divisor: int
) -> tuple[list[Any], list[Any], int]:
    """(trades, cash flows, deals that could not be paired) of the open account, for the copy-trading analysis (T18).
    MT5 keeps the stop-loss an order was placed with, not one added later: "no stop" can be a little too high."""
    stops: dict[int, float] = {}
    for o in orders or ():
        if float(getattr(o, "sl", 0) or 0) > 0:
            stops.setdefault(int(o.position_id), float(o.sl))
    live = {int(getattr(p, "identifier", 0) or p.ticket): p for p in positions or ()}
    for k, p in live.items():
        if float(p.sl or 0) > 0:
            stops[k] = float(p.sl)
    flows, charges, groups = [], [], defaultdict(list)
    for d in deals or ():
        if int(d.type) in (DEAL_TYPE_BUY, DEAL_TYPE_SELL):
            groups[int(d.position_id)].append(d)
        elif int(d.type) in DEAL_TYPES_COMMISSION:  # daily or monthly commission: a cost of trading
            charges.append(d)
        elif float(d.profit):  # deposits, withdrawals, credit
            flows.append(CashFlow(time=_time(d, clock), amount=float(d.profit) / divisor))
    trades, unpaired = [], 0
    for pos, ds in groups.items():
        ins = [d for d in ds if int(d.entry) == DEAL_ENTRY_IN]
        outs = [d for d in ds if int(d.entry) != DEAL_ENTRY_IN]
        if not ins or not (outs or pos in live):
            unpaired += 1
            continue
        size = sum(float(d.volume) for d in ins)
        entry = sum(float(d.price) * float(d.volume) for d in ins) / size
        fees = sum(float(d.commission) + float(getattr(d, "fee", 0.0)) for d in ds) / divisor
        base: dict[str, Any] = {"symbol": str(ins[0].symbol), "side": 1 if int(ins[0].type) == DEAL_TYPE_BUY else -1,
                                "opened": _time(ins[0], clock), "open_price": entry, "stop": stops.get(pos)}  # fmt: skip
        out_size = sum(float(d.volume) for d in outs)
        if outs:
            trades.append(TraderTrade(
                id=str(pos), lots=out_size, closed=max(_time(d, clock) for d in outs), commission=fees,
                close_price=sum(float(d.price) * float(d.volume) for d in outs) / out_size,
                profit=sum(float(d.profit) for d in outs) / divisor, swap=sum(float(d.swap) for d in outs) / divisor,
                stopped_out=any(_REASONS.get(int(d.reason)) is CloseReason.STOP_LOSS for d in outs), **base))  # fmt: skip
        if pos in live:
            p = live[pos]
            trades.append(TraderTrade(
                id=f"{pos}-open", lots=float(p.volume), closed=None, close_price=float(p.price_current),
                profit=float(p.profit) / divisor, swap=float(p.swap) / divisor, commission=0.0 if outs else fees, **base))  # fmt: skip
    for d in charges:  # belongs to the last trade closed before it
        done = [(t.closed, i) for i, t in enumerate(trades) if t.closed is not None]
        if done:
            at = _time(d, clock)
            i = max((x for x in done if x[0] <= at), default=min(done))[1]
            fee = (float(d.profit) + float(d.commission)) / divisor
            trades[i] = trades[i].model_copy(update={"commission": trades[i].commission + fee})
    return trades, flows, unpaired


def deal_from(d: Any, clock: ServerClock, digits: int, divisor: int) -> Deal | None:
    """Trade, commission and swap deals; deposits/withdrawals/bonuses are not trading events."""
    dtype, entry = int(d.type), int(d.entry)
    common: dict[str, Any] = {
        "id": str(d.ticket),
        "symbol": str(d.symbol),
        "time": _time(d, clock),
        "position_id": str(d.position_id) if d.position_id else None,
        "order_id": str(d.order) if d.order else None,
        "commission": money(d.commission, divisor) + money(getattr(d, "fee", 0.0), divisor),
        "swap": money(d.swap, divisor),
    }
    if dtype in (DEAL_TYPE_BUY, DEAL_TYPE_SELL):
        is_exit = entry in (DEAL_ENTRY_OUT, DEAL_ENTRY_OUT_BY, DEAL_ENTRY_INOUT)
        return Deal(
            kind=DealKind.EXIT if is_exit else DealKind.ENTRY,
            side=Side.BUY if dtype == DEAL_TYPE_BUY else Side.SELL,
            lots=lots(d.volume),
            price=dec(d.price, digits),
            profit=money(d.profit, divisor),
            reason=_REASONS.get(int(d.reason), CloseReason.MANUAL) if is_exit else None,
            **common,
        )
    if dtype in DEAL_TYPES_COMMISSION:
        common["commission"] = money(d.profit, divisor) + common["commission"]
        return Deal(kind=DealKind.COMMISSION, **common)
    return None
