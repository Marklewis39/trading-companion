"""MetaTrader 4 with the TradeBridge helper, as seen from the shared folder: a thread that answers real files the way
``TradeBridge.mq4`` does, with MT4's habits (a part-closed order gets a new number and loses its comment)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from app.connectors.mt4.bridge import PROTOCOL

from .fake_mt5 import NOW, server_epoch

LOGIN = 5001


class FakeMt4:
    def __init__(
        self, root: Path, *, trade_mode: int = 0, protocol: int = PROTOCOL, login: int = LOGIN
    ) -> None:
        self.dir = root / str(login)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.login, self.trade_mode, self.protocol = login, trade_mode, protocol
        self.bid, self.ask, self.balance = 1.08000, 1.08010, 10_000.0
        self.algo = self.online = True
        self.open: dict[int, dict[str, Any]] = {}
        self.closed: list[dict[str, Any]] = []
        self.next = 100
        self.sends: list[dict[str, str]] = []
        self.silent_after: str | None = None  # carry this command out, but lose the answer
        self.loading = 0
        self.refuse: list[int] = []
        self.running = threading.Event()
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None

    # ------------------------------------------------------------ the EA

    def start(self) -> FakeMt4:
        for old in self.dir.glob("re[qs]_*"):
            old.unlink()
        self.running.set()
        self.beat()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        self.running.clear()
        if self.thread:
            self.thread.join()
        (self.dir / "state.json").unlink(missing_ok=True)

    def _run(self) -> None:
        last = 0.0
        while self.running.is_set():
            if time.monotonic() - last > 0.1:
                self.beat()
                last = time.monotonic()
            for f in self.dir.glob("req_*.json"):
                try:
                    q = json.loads(f.read_text())
                    f.unlink()
                except OSError:  # held by another program: the next round, like the helper
                    continue
                self.answer(f.stem[4:], q)
            time.sleep(0.003)

    def save(self, name: str, body: Any) -> None:
        part = self.dir / (name + ".part")
        with self.lock:  # the tests call ``beat`` too
            for _ in range(200):
                try:
                    part.write_text(json.dumps(body))
                    part.replace(self.dir / name)
                    return
                except PermissionError:  # being read, or held by a virus scanner
                    time.sleep(0.005)

    def beat(self) -> None:
        at = server_epoch(NOW)
        self.save("state.json", {
            "protocol": self.protocol, "utc": int(time.time()), "login": self.login, "server": "Fake-Demo", "currency": "USD",
            "leverage": 100, "trade_mode": self.trade_mode, "balance": self.balance, "equity": self.balance, "margin": 0.0,
            "connected": self.online, "algo": self.algo, "account_trade": True, "account_expert": True,
            "prices": {"EURUSD": [at, self.bid, self.ask]}})  # fmt: skip

    def answer(self, rid: str, q: dict[str, str]) -> None:
        if int(time.time()) > int(q["until"]):
            code, data = 128, None
        else:
            code, data = getattr(self, "do_" + q["cmd"].lower())(q)
        if q["cmd"] == self.silent_after:
            self.silent_after = None
            return
        self.save(f"res_{rid}.json", {"ok": code == 0, "code": code, "message": f"error {code}" if code else "",
                                      "server_time": server_epoch(NOW), "data": data})  # fmt: skip

    # ------------------------------------------------------------ questions

    def do_symbols(self, q: dict[str, str]) -> tuple[int, Any]:
        if q.get("symbol", "EURUSD") != "EURUSD":
            return 4106, None
        return 0, [{"name": "EURUSD", "path": "Forex/EURUSD", "base": "EUR", "profit": "USD", "calc": 0, "digits": 5,
                    "point": 0.00001, "tick_size": 0.00001, "tick_value": 1.0, "contract": 100000.0, "lot_min": 0.01,
                    "lot_max": 100.0, "lot_step": 0.01, "stops": 0, "margin": 1080.0, "trade_mode": 4, "swap_type": 0,
                    "swap_long": -7.5, "swap_short": 2.1, "swap_day": 3}]  # fmt: skip

    def do_quote(self, q: dict[str, str]) -> tuple[int, Any]:
        return 4106, None

    def do_bars(self, q: dict[str, str]) -> tuple[int, Any]:
        if self.loading:
            self.loading -= 1
            return 4066, None
        step, now = int(q["period"]) * 60, server_epoch(NOW)
        hi = min(int(q.get("to", now)), now)
        lo = int(q["from"]) if "from" in q else now // step * step - step * (int(q["count"]) - 1)
        return 0, [[t, 1.08, 1.081, 1.079, 1.0805, 7] for t in range(-(-lo // step) * step, hi + 1, step)]

    def do_orders(self, q: dict[str, str]) -> tuple[int, Any]:
        return 0, list(self.open.values())

    def do_history(self, q: dict[str, str]) -> tuple[int, Any]:
        return 0, [r for r in self.closed if r["closed"] >= int(q["from"])]

    def do_check(self, q: dict[str, str]) -> tuple[int, Any]:
        return (134 if float(q["lots"]) > 5 else 0), None

    def do_open(self, q: dict[str, str]) -> tuple[int, Any]:
        self.sends.append(q)
        if self.refuse:
            return self.refuse.pop(0), None
        known = next((r for r in [*self.open.values(), *self.closed] if r["magic"] == int(q["magic"])), None)
        if known is None:
            kind = int(q["type"])
            price = self.ask if kind == 0 else self.bid if kind == 1 else float(q["price"])
            known = self.add(
                kind, float(q["lots"]), price, float(q["sl"]), float(q["tp"]), int(q["magic"]), q["comment"]
            )
        return 0, {"ticket": known["ticket"], "price": known["price"]}

    def add(self, kind: int, lots: float, price: float, sl: float = 0, tp: float = 0, magic: int = 0,
            comment: str = "") -> dict[str, Any]:  # fmt: skip
        self.next += 1
        self.open[self.next] = {
            "ticket": self.next, "symbol": "EURUSD", "type": kind, "lots": lots, "price": price, "time": server_epoch(NOW),
            "sl": sl, "tp": tp, "close": self.bid, "closed": 0, "expires": 0, "profit": 0.0, "swap": 0.0,
            "commission": -0.5, "magic": magic, "comment": comment}  # fmt: skip
        return self.open[self.next]

    def do_modify(self, q: dict[str, str]) -> tuple[int, Any]:
        r = self.open.get(int(q["ticket"]))
        if r is None:
            return 4108, None
        r |= {"sl": float(q["sl"]), "tp": float(q["tp"])}
        return 0, None

    def do_delete(self, q: dict[str, str]) -> tuple[int, Any]:
        return (0 if self.open.pop(int(q["ticket"]), None) else 4108), None

    def do_close(self, q: dict[str, str]) -> tuple[int, Any]:
        r = self.open.get(int(q["ticket"]))
        if r is None:
            return 4108, None
        self.finish(r["ticket"], float(q["lots"]), self.bid)
        return 0, {"ticket": r["ticket"], "price": self.bid}

    def finish(self, ticket: int, lots: float, price: float, note: str = "") -> None:
        r = self.open.pop(ticket)
        rest = round(r["lots"] - lots, 2)
        if rest > 0:
            new = self.add(r["type"], rest, r["price"], r["sl"], r["tp"], r["magic"], f"from #{ticket}")
            new["time"] = r["time"]
            r["comment"] = f"to #{new['ticket']}"
        r |= {"lots": lots, "close": price, "closed": server_epoch(NOW), "comment": r["comment"] + note,
              "profit": round((price - r["price"]) * lots * 100_000, 2)}  # fmt: skip
        self.closed.append(r)
