"""The app's side of the MetaTrader 4 bridge (T04).

MetaTrader 4 has no interface for other programs, so the Expert Advisor ``TradeBridge`` runs inside it and the two
exchange small files in MetaTrader's shared folder: ``<Common\\Files>\\TradingCompanion\\mt4\\<login>``.

- ``state.json``: written by the EA a few times a second: heartbeat, account and prices.
- ``req_<id>.json``: one question from the app. The EA deletes it before it acts, so a restart cannot repeat it, and
  ignores it once ``until`` has passed, so an order can never wait in the folder and fire later.
- ``res_<id>.json``: the answer, ``{ok, code, message, server_time, data}``.

Files instead of a network socket: no DLL has to be allowed, no port is open, and nothing outside this PC can reach it.

``Mt4Api`` then speaks like the ``MetaTrader5`` Python package, so the MT5 connector's tested trading logic is used
unchanged for MT4.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path
from types import SimpleNamespace as Row
from typing import Any

from ..errors import AuthFailed, ConnectionLost, ConnectorError, NotFound, UnknownError
from ..mt5 import mapping as m
from ..mt5.terminals import data_dirs

PROTOCOL = 1
# MODE_SWAPTYPE: 0 points, 1 base currency, 2 yearly interest, 3 margin currency
MT4_SWAP = {0: m.SWAP_MODE_POINTS, 1: m.SWAP_MODE_CURRENCY_SYMBOL, 2: m.SWAP_MODE_INTEREST_CURRENT,
            3: m.SWAP_MODE_CURRENCY_MARGIN}  # fmt: skip
EA_NAME = "TradeBridge.mq4"
ALIVE_S = 5.0  # no heartbeat for this long: MetaTrader is closed, frozen or the EA was removed
HISTORY_LOADING = 4066  # the terminal is downloading the candles: ask again
PERIODS = {
    1: 1,
    5: 5,
    15: 15,
    30: 30,
    16385: 60,
    16388: 240,
    16408: 1440,
    32769: 10080,
}  # MT5 code -> minutes
OP_BUY, OP_SELL, OP_BALANCE = 0, 1, 6

# MetaTrader 4 error -> the MT5 return code with the same meaning
_ERRORS = {
    1: 10025, 4: 10011, 6: 10031, 8: 10024, 64: 10017, 65: 10017, 128: 10012, 129: 10015, 130: 10016, 131: 10014,
    132: 10018, 133: 10017, 134: 10019, 135: 10020, 136: 10021, 137: 10024, 138: 10004, 141: 10024, 142: 10012,
    143: 10012, 145: 10029, 146: 10028, 147: 10022, 148: 10040, 149: 10040, 150: 10045, 4106: 10017, 4107: 10015,
    4108: 10036, 4109: 10017, 4110: 10042, 4111: 10043,
}  # fmt: skip


def ea_source() -> Path:
    bundled = getattr(sys, "_MEIPASS", None)
    root = Path(bundled) if bundled else Path(__file__).resolve().parents[4]
    return root / "bridges" / "mt4" / "MQL4" / "Experts" / EA_NAME


def install() -> list[Path]:
    """Copy the EA into every MetaTrader 4 on this PC and compile it. Returns the programs it was put in."""
    done = []
    for program, data in data_dirs().items():
        experts = data / "MQL4" / "Experts"
        if not experts.is_dir():
            continue  # a MetaTrader 5
        target = experts / EA_NAME
        new = ea_source().read_bytes()
        if not target.exists() or target.read_bytes() != new or not target.with_suffix(".ex4").exists():
            shutil.copyfile(ea_source(), target)
            editor = program / "metaeditor.exe"
            if editor.exists():  # otherwise MetaTrader compiles it when it starts
                subprocess.run([str(editor), f"/compile:{target}"], timeout=60, check=False)
        done.append(program)
    return done


class Bridge:
    def __init__(
        self, root: Path | None = None, *, login: int | None = None, now: Callable[[], float] = time.time
    ) -> None:
        from app.news.sources import common_files_dir  # here, not above: app.news loads the connectors itself

        self.root = root or common_files_dir() / "TradingCompanion" / "mt4"
        self.wanted, self._now = login, now
        self.folder: Path | None = None

    def _state(self, folder: Path) -> dict[str, Any] | None:
        """The EA's last heartbeat, or None when it is too old."""
        for _ in range(5):
            try:
                s: dict[str, Any] = json.loads(
                    (folder / "state.json").read_text(encoding="utf-8", errors="replace")
                )
                return s if abs(self._now() - float(s["utc"])) < ALIVE_S else None
            except FileNotFoundError:
                return None
            except (OSError, ValueError, KeyError):  # being replaced at this very moment
                time.sleep(0.01)
        return None

    def find(self) -> dict[str, Any]:
        """The running terminal."""
        alive = {}
        for folder in self.root.iterdir() if self.root.is_dir() else ():
            s = self._state(folder) if folder.is_dir() else None
            if s is not None and self.wanted in (None, int(s.get("login", 0))):
                alive[folder] = s
        if not alive:
            raise ConnectionLost("MetaTrader 4 is not running with the TradeBridge helper on a chart.")
        if len(alive) > 1:
            raise UnknownError("Two MetaTrader 4 accounts are open with TradeBridge. Keep it on one of them.")
        self.folder, state = next(iter(alive.items()))
        if int(state.get("protocol", 0)) != PROTOCOL:
            old = int(state.get("protocol", 0)) < PROTOCOL
            raise UnknownError(
                "The TradeBridge helper in MetaTrader 4 is older than this app. Connect again: the app has put the new one "
                "in place, then drag it onto the chart again." if old else
                "The TradeBridge helper in MetaTrader 4 is newer than this app. Update the app."
            )  # fmt: skip
        if not int(state.get("login", 0)):
            raise AuthFailed("MetaTrader 4 is open but not logged in to a trading account.")
        return state

    def state(self) -> dict[str, Any]:
        s = self._state(self.folder) if self.folder is not None else None
        if s is None:
            raise ConnectionLost("MetaTrader 4 stopped answering")
        return s

    def ask(self, cmd: str, *, timeout: float = 10.0, **args: Any) -> tuple[int, str, Any]:
        """(MT4 error code or 0, message, data). ``ConnectionLost`` when no answer came: the result is unknown."""
        self.state()
        assert self.folder is not None
        rid = uuid.uuid4().hex[:16]
        body = {"cmd": cmd, "until": int(self._now() + timeout * 0.6), **args}
        text = (
            "{" + ",".join(f'"{k}":"{v}"' for k, v in body.items()) + "}"
        )  # flat, only text: easy to read in MQL4
        if "\\" in text or any('"' in str(v) for v in body.values()) or not text.isascii():
            raise UnknownError("a value the MetaTrader 4 bridge cannot carry")
        req, res = self.folder / f"req_{rid}.json", self.folder / f"res_{rid}.json"
        part = req.with_suffix(".part")
        for left in range(20, -1, -1):
            try:
                part.write_text(text, encoding="ascii")
                part.replace(req)
                break
            except OSError as e:  # a virus scanner may hold a new file for a moment
                if not left:
                    raise ConnectionLost("could not write to MetaTrader's shared folder") from e
                time.sleep(0.02)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if res.exists():
                try:
                    r = json.loads(res.read_text(encoding="utf-8", errors="replace"))
                    res.unlink()
                    return int(r["code"]), str(r["message"]), r.get("data")
                except (OSError, ValueError):
                    pass  # not free yet
            time.sleep(0.01)
        with contextlib.suppress(OSError):  # it expires by itself
            req.unlink(missing_ok=True)
        raise ConnectionLost(f"MetaTrader 4 did not answer {cmd} in time")

    def get(self, cmd: str, **args: Any) -> Any:
        code, message, data = self.ask(cmd, **args)
        if code == 128:  # MetaTrader was busy and read the question after its time
            raise ConnectionLost(f"MetaTrader 4 was too slow to answer {cmd}")
        if code:
            raise (NotFound if code == 4106 else UnknownError)(f"MetaTrader 4: {message or code}")
        return data


class Mt4Api:
    """The functions of the ``MetaTrader5`` package that the MT5 connector uses, answered by MetaTrader 4."""

    def __init__(self, bridge: Bridge | None = None) -> None:
        self.bridge = bridge or Bridge()
        self._error = (0, "")
        self._infos: dict[str, Row] = {}
        self._magics: dict[int, str] = {}  # order number -> our tag: a part-closed order loses its comment
        self._stamps: dict[str, tuple[float, float, int]] = {}

    @staticmethod
    def magic(tag: str) -> int:
        return int(tag[2:10], 16) & 0x7FFFFFFF or 1

    def remember(self, tags: Iterable[str]) -> None:
        self._magics |= {self.magic(t): t for t in tags}

    # ------------------------------------------------------------ terminal

    def initialize(self, **_: Any) -> bool:
        self.bridge.find()
        self._infos.clear()
        return True

    def shutdown(self) -> None:
        return None

    def last_error(self) -> tuple[int, str]:
        return self._error

    def account_info(self) -> Row | None:
        s = self.bridge.state()
        if not s["connected"]:
            return None  # the terminal itself has no line to the broker
        return Row(login=s["login"], server=s["server"], currency=s["currency"], name="", balance=s["balance"],
                   equity=s["equity"], margin=s["margin"], leverage=s["leverage"], trade_mode=s["trade_mode"],
                   margin_mode=m.ACCOUNT_MARGIN_MODE_HEDGING, trade_allowed=s["account_trade"],
                   trade_expert=s["account_expert"])  # fmt: skip

    def terminal_info(self) -> Row:
        return Row(trade_allowed=bool(self.bridge.state()["algo"]))

    # ------------------------------------------------------------ markets

    def _info(self, r: dict[str, Any]) -> Row:
        six = len(str(r["base"])) == 3 and len(str(r["profit"])) == 3 and r["base"] != r["profit"]
        forex = (
            int(r["calc"]) == 0 and six and str(r["name"])[:6].upper() == f"{r['base']}{r['profit']}".upper()
        )
        info = Row(
            name=r["name"], visible=True, path=r.get("path", ""), currency_base=r["base"] if forex else "",
            currency_margin=r["base"] if forex else "",  # not reported for CFDs: fee type 3 is then logged, not guessed
            currency_profit=r["profit"], trade_calc_mode=m.SYMBOL_CALC_MODE_FOREX if forex else m.SYMBOL_CALC_MODE_CFDINDEX,
            digits=r["digits"], point=r["point"], trade_tick_size=r["tick_size"], trade_tick_value=r["tick_value"],
            trade_contract_size=r["contract"], volume_min=r["lot_min"], volume_max=r["lot_max"],
            volume_step=r["lot_step"], trade_stops_level=r["stops"], trade_freeze_level=r.get("freeze", 0),
            trade_mode=r["trade_mode"], filling_mode=0,
            swap_mode=MT4_SWAP.get(int(r["swap_type"]), m.SWAP_MODE_DISABLED),
            swap_long=r["swap_long"], swap_short=r["swap_short"], swap_rollover3days=r["swap_day"], margin=r["margin"],
        )  # fmt: skip
        self._infos[str(r["name"])] = info
        return info

    def symbols_get(self) -> list[Row]:
        return [self._info(r) for r in self.bridge.get("SYMBOLS", timeout=20)]

    def symbol_select(self, symbol: str, on: bool) -> bool:
        return True  # ``symbol_info`` adds it to Market Watch when needed

    def symbol_info(self, symbol: str) -> Row | None:
        try:
            return self._infos.get(symbol) or self._info(self.bridge.get("SYMBOLS", symbol=symbol)[0])
        except (NotFound, IndexError):
            return None

    def symbol_info_tick(self, symbol: str) -> Row | None:
        p = self.bridge.state()["prices"].get(symbol)
        if p is None:
            try:
                p = self.bridge.get("QUOTE", symbol=symbol)
            except NotFound:
                return None
        at, bid, ask = int(p[0]), float(p[1]), float(p[2])
        # MT4 knows the second only: number the changes within it, so none looks like the one before
        seen = self._stamps.get(symbol)
        if seen is None or (bid, ask) != seen[:2] or at * 1000 > seen[2]:
            same_second = seen is not None and seen[2] // 1000 == at
            self._stamps[symbol] = (
                bid,
                ask,
                min(seen[2] + 1, at * 1000 + 999) if seen and same_second else at * 1000,
            )
        return Row(bid=bid, ask=ask, time=at, time_msc=self._stamps[symbol][2])

    def order_calc_margin(self, kind: int, symbol: str, volume: float, price: float) -> float | None:
        info = self.symbol_info(symbol)
        return float(info.margin) * volume if info is not None else None

    def _bars(self, symbol: str, code: int, **span: Any) -> list[dict[str, Any]] | None:
        for _ in range(8):  # the first question makes MetaTrader download the candles: "load more history"
            err, message, rows = self.bridge.ask(
                "BARS", symbol=symbol, period=PERIODS[code], timeout=20, **span
            )
            if err != HISTORY_LOADING:
                break
            time.sleep(0.5)
        if err and err != HISTORY_LOADING:
            self._error = (err, message)
            return None
        names = ("time", "open", "high", "low", "close", "tick_volume")
        return [dict(zip(names, r, strict=True)) | {"real_volume": 0, "spread": 0} for r in rows or []]

    def copy_rates_range(self, symbol: str, code: int, start: Any, end: Any) -> Any:
        return self._bars(symbol, code, **{"from": int(start.timestamp()), "to": int(end.timestamp())})

    def copy_rates_from_pos(self, symbol: str, code: int, pos: int, count: int) -> Any:
        return self._bars(symbol, code, pos=pos, count=count)

    def copy_ticks_from(self, *_: Any) -> None:
        return None  # MT4 keeps no ticks: the newest price is used

    # ------------------------------------------------------------ account

    def _tag(self, r: dict[str, Any]) -> str:
        return self._magics.get(int(r["magic"])) or str(r["comment"])

    @staticmethod
    def _set_roots(rows: list[dict[str, Any]]) -> None:
        """MT4 gives the rest of a part-closed order a new number and the note "from #12" ("to #13" on the old one).
        The parts share their opening time and price; ``root`` is the first number, which the app keeps using."""
        first: dict[tuple[Any, ...], int] = {}

        def key(r: dict[str, Any]) -> tuple[Any, ...]:
            return tuple(r[k] for k in ("symbol", "type", "time", "price", "magic"))

        def part(r: dict[str, Any]) -> bool:
            return str(r["comment"]).startswith(("from #", "to #"))

        for r in filter(part, rows):
            first[key(r)] = min(first.get(key(r), int(r["ticket"])), int(r["ticket"]))
        for r in rows:
            r["root"] = first[key(r)] if part(r) else int(r["ticket"])

    def _open(self) -> list[Row]:
        """``ticket`` is the order's first number, ``now`` the one MetaTrader uses at the moment."""
        rows = self.bridge.get("ORDERS")
        parts = [int(r["time"]) for r in rows if str(r["comment"]).startswith("from #")]
        before = self.bridge.get("HISTORY", **{"from": min(parts)}) if parts else []
        self._set_roots([*rows, *before])
        return [
            Row(ticket=int(r["root"]), now=int(r["ticket"]), symbol=r["symbol"], type=int(r["type"]), volume=r["lots"],
                volume_current=r["lots"], volume_initial=r["lots"], price_open=r["price"], time=r["time"],
                time_setup=r["time"], time_expiration=r["expires"], type_time=m.ORDER_TIME_SPECIFIED if r["expires"] else 0,
                sl=r["sl"], tp=r["tp"], swap=r["swap"], commission=r["commission"], profit=r["profit"],
                price_current=r["close"], comment=self._tag(r), magic=r["magic"])
            for r in rows
        ]  # fmt: skip

    def positions_get(self, *, ticket: int | None = None, symbol: str | None = None) -> list[Row]:
        return [p for p in self._open() if p.type in (OP_BUY, OP_SELL) and ticket in (None, p.ticket) and symbol in (None, p.symbol)]  # fmt: skip

    def orders_get(self, *, ticket: int | None = None, symbol: str | None = None) -> list[Row]:
        return [p for p in self._open() if 2 <= p.type <= 5 and ticket in (None, p.ticket) and symbol in (None, p.symbol)]  # fmt: skip

    def history_deals_get(
        self, *span: Any, position: int | None = None, ticket: int | None = None
    ) -> list[Row] | None:
        """MT4 keeps whole orders: each becomes an entry and an exit. Only what the Account History tab shows."""
        if ticket is not None:
            return None
        lo, hi = (int(t.timestamp()) for t in span) if span else (0, 2**31 - 1)
        closed = self.bridge.get("HISTORY", **{"from": lo, "timeout": 20})
        out: list[Row] = []
        parts: dict[int, list[dict[str, Any]]] = {}
        live = [{**r, "closed": 0} for r in self.bridge.get("ORDERS")]
        self._set_roots([*closed, *live])
        for r in [*closed, *live]:
            if int(r["type"]) >= OP_BALANCE:
                out.append(self._deal(r, r["closed"], entry=0, type=2, profit=r["profit"]))
            elif int(r["type"]) in (OP_BUY, OP_SELL):
                parts.setdefault(int(r["root"]), []).append(r)
        for root, rows in parts.items():
            first = rows[0]
            size = round(sum(float(r["lots"]) for r in rows), 8)
            entry_tag = next((t for t in (self._tag(r) for r in rows) if t.startswith("tc")), "")
            out.append(self._deal(first, first["time"], ticket=root * 10, position_id=root, entry=m.DEAL_ENTRY_IN,
                                  volume=size, price=first["price"], comment=entry_tag))  # fmt: skip
            for r in rows:
                if r["closed"]:
                    out.append(self._deal(r, r["closed"], ticket=int(r["ticket"]) * 10 + 1, position_id=root,
                                          entry=m.DEAL_ENTRY_OUT, type=1 - int(r["type"]), volume=r["lots"],
                                          price=r["close"], profit=r["profit"], swap=r["swap"],
                                          commission=r["commission"], reason=self._reason(r)))  # fmt: skip
        return [d for d in out if lo <= d.time <= hi and position in (None, d.position_id)]

    @staticmethod
    def _deal(r: dict[str, Any], at: int, **over: Any) -> Row:
        base = {"ticket": int(r["ticket"]) * 10, "symbol": r["symbol"], "time": int(at), "position_id": 0,
                "order": int(r["ticket"]), "commission": 0.0, "swap": 0.0, "fee": 0.0, "type": int(r["type"]), "entry": 0,
                "volume": 0.0, "price": 0.0, "profit": 0.0, "reason": 0, "comment": "", "magic": r["magic"]}  # fmt: skip
        return Row(**(base | over))

    @staticmethod
    def _reason(r: dict[str, Any]) -> int:
        note = str(r["comment"]).lower()
        if "so:" in note:
            return m.DEAL_REASON_SO
        for mark, level, reason in (("[sl]", "sl", m.DEAL_REASON_SL), ("[tp]", "tp", m.DEAL_REASON_TP)):
            # some brokers leave the mark out; a close exactly at the level says the same
            if mark in note or (float(r[level]) and abs(float(r["close"]) - float(r[level])) < 1e-9):
                return reason
        return 0

    def history_orders_get(self, *span: Any) -> list[Row]:
        rows = self.bridge.get("HISTORY", **{"from": 0, "timeout": 20})
        self._set_roots(rows)
        return [
            Row(position_id=int(r["root"]), sl=r["sl"]) for r in rows if int(r["type"]) in (OP_BUY, OP_SELL)
        ]

    # ------------------------------------------------------------ trading

    def order_check(self, q: dict[str, Any]) -> Row | None:
        err, message, _ = self.bridge.ask(
            "CHECK", symbol=q["symbol"], type=int(q["type"]) % 2, lots=q["volume"]
        )
        return Row(retcode=_ERRORS.get(err, 10011) if err else 0, comment=message)

    def order_send(self, q: dict[str, Any]) -> Row | None:
        action = q["action"]
        ticket = int(q.get("position") or q.get("order") or 0)
        args: dict[str, Any]
        if action in (m.TRADE_ACTION_DEAL, m.TRADE_ACTION_PENDING) and not ticket:
            magic = self.magic(q["comment"])
            self._magics[magic] = q["comment"]
            cmd, args = "OPEN", {"symbol": q["symbol"], "type": q["type"], "lots": q["volume"], "price": q["price"],
                                 "sl": q["sl"], "tp": q["tp"], "slippage": q["deviation"], "magic": magic,
                                 "comment": q["comment"], "expires": q.get("expiration", 0)}  # fmt: skip
        else:
            now = next((p.now for p in self._open() if p.ticket == ticket), None)
            if now is None:
                return Row(retcode=10036, comment="", order=0, deal=0, price=0.0)
            if action == m.TRADE_ACTION_DEAL:
                cmd, args = "CLOSE", {"lots": q["volume"], "slippage": q["deviation"]}
            elif action == m.TRADE_ACTION_REMOVE:
                cmd, args = "DELETE", {}
            else:
                cmd, args = "MODIFY", {"price": q.get("price", 0), "sl": q["sl"], "tp": q["tp"], "expires": q.get("expiration", 0)}  # fmt: skip
            args["ticket"] = now
        try:
            err, message, data = self.bridge.ask(cmd, timeout=15, **args)
        except ConnectorError as e:  # nobody knows whether it arrived: the caller looks for the order
            self._error = (-1, str(e))
            return None
        data = data or {}
        rc = _ERRORS.get(err, 10011) if err else m.RETCODE_DONE
        return Row(
            retcode=rc,
            comment=message,
            order=int(data.get("ticket", 0)),
            deal=0,
            price=data.get("price", 0.0),
        )
