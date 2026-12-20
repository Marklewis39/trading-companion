"""Where prices and the account come from (T06): every platform the user can choose, what it needs, and how to
connect it. The setup screens are drawn from this list, so a new connector needs one entry here and nothing else.

Rules for every entry:
- Keys are trade-only. A key that can withdraw is refused by its connector; nothing here can move money.
- A real-money account is connected read-only (``allow_live`` stays off), as with MetaTrader 5.
- Keys come from the vault (Windows Credential Manager) and are never part of the settings.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.api.vault import CredentialKind as K
from app.api.vault import Vault
from app.connectors.base import Capability, Connector
from app.connectors.errors import AuthFailed, ConnectionLost, ConnectorError


@dataclass(frozen=True)
class Choice:
    """One setting: pick an option (``options``: value -> label). ``only_if``: shown for these other answers."""

    key: str
    label: str
    options: dict[str, str]
    only_if: tuple[str, tuple[str, ...]] | None = None

    @property
    def default(self) -> str:
        return next(iter(self.options))


@dataclass(frozen=True)
class Secret:
    kind: K
    label: str
    only_if: tuple[str, tuple[str, ...]] | None = None
    optional: bool = False


@dataclass(frozen=True)
class Platform:
    id: str
    name: str
    about: str
    steps: tuple[str, ...]
    connect: Callable[[dict[str, str], Vault, Path], Awaitable[tuple[Connector, dict[str, Any]]]]
    choices: tuple[Choice, ...] = ()
    secrets: tuple[Secret, ...] = ()
    watch: tuple[str, ...] = ()  # watched when none of the user's markets exist there

    def settings(self, given: Mapping[str, str]) -> dict[str, str]:
        """The given answers, with the default for anything missing or unknown."""
        return {c.key: given[c.key] if given.get(c.key) in c.options else c.default for c in self.choices}

    def needed(self, settings: Mapping[str, str]) -> list[Secret]:
        return [s for s in self.secrets if s.only_if is None or settings.get(s.only_if[0]) in s.only_if[1]]

    def missing(self, settings: Mapping[str, str], vault: Vault) -> list[str]:
        have = {r.kind for r in vault.refs()}
        return [s.label for s in self.needed(settings) if not s.optional and s.kind not in have]


def _key(vault: Vault, kind: K) -> str:
    value = vault.latest(kind)
    if value is None:
        raise AuthFailed(f"The {kind.value.replace('_', ' ')} is not saved on this PC yet.")
    return value


def _source(
    kind: str,
    home: str,
    label: str,
    account: str,
    *,
    demo: bool = False,
    real: bool = False,
    currency: str = "USD",
) -> dict[str, Any]:
    """``home``: the folder of this platform's practice account and journal, separate from the others."""
    return {"kind": kind, "home": home, "label": label, "account": account, "demo": demo, "real": real,
            "currency": currency}  # fmt: skip


async def _crypto(s: dict[str, str], vault: Vault, home: Path) -> tuple[Connector, dict[str, Any]]:
    from app.connectors.crypto import CryptoConnector, CryptoSettings

    access = s["access"]
    keys: dict[str, Any] = {}
    if access != "prices":
        keys = {"api_key": _key(vault, K.EXCHANGE_API_KEY), "secret": _key(vault, K.EXCHANGE_API_SECRET),
                "password": vault.latest(K.EXCHANGE_PASSPHRASE) if s["exchange"] in NEED_PASSPHRASE else None}  # fmt: skip
    swap = s["market"] == "swap"
    conn = CryptoConnector(
        CryptoSettings(
            exchange=s["exchange"], market_type="swap" if swap else "spot", testnet=access == "testnet"
        ),
        **keys,
    )
    await conn.connect()
    name = EXCHANGES[s["exchange"]]
    what = {"prices": "live prices, no account", "testnet": "TESTNET", "real": "REAL money, read-only"}[
        access
    ]
    return conn, _source("crypto", f"crypto-{s['exchange']}-{s['market']}", f"{name} · {what}",
                         f"{s['exchange']}:{s['market']}:{access}", demo=access == "testnet", real=access == "real",
                         currency="USDT")  # fmt: skip


async def _deriv(s: dict[str, str], vault: Vault, home: Path) -> tuple[Connector, dict[str, Any]]:
    from app.connectors.deriv import DerivPrices

    conn = DerivPrices()
    await conn.connect()
    return conn, _source("deriv", "deriv", "Live prices from Deriv, no account", "deriv:prices")


async def _mt4(s: dict[str, str], vault: Vault, home: Path) -> tuple[Connector, dict[str, Any]]:
    from app.connectors.mt4 import Mt4Connector, install

    try:
        programs = await asyncio.to_thread(install)  # first time, or a newer helper came with an app update
    except (OSError, subprocess.SubprocessError):
        programs = []
    conn = Mt4Connector()
    try:
        await conn.connect()
    except ConnectionLost as e:
        hint = ("The helper TradeBridge is now in your MetaTrader 4: restart it, then drag TradeBridge from Navigator, "
                "Expert Advisors, onto any chart." if programs else
                "No MetaTrader 4 was found on this PC. Install it from your broker and start it once.")  # fmt: skip
        raise ConnectionLost(f"{e} {hint}") from e
    acct = await conn.account()
    what = "demo account" if conn.is_demo else "REAL money, read-only"
    login = acct.account_id.rsplit(":", 1)[-1]
    return conn, _source("mt4", f"mt4-{login}", f"MetaTrader 4 · {what}", acct.account_id, demo=conn.is_demo,
                         real=conn.is_real, currency=acct.currency)  # fmt: skip


async def _alpaca(s: dict[str, str], vault: Vault, home: Path) -> tuple[Connector, dict[str, Any]]:
    from app.connectors.alpaca import AlpacaConnector, AlpacaSettings

    paper = s["access"] == "paper"
    conn = AlpacaConnector(AlpacaSettings(paper=paper), key_id=_key(vault, K.ALPACA_KEY_ID),
                           secret=_key(vault, K.ALPACA_SECRET))  # fmt: skip
    await conn.connect()
    return conn, _source("alpaca", f"alpaca-{s['access']}", f"Alpaca · {'paper account' if paper else 'REAL money, read-only'}",
                         f"alpaca:{s['access']}", demo=paper, real=not paper)  # fmt: skip


async def _ctrader(s: dict[str, str], vault: Vault, home: Path) -> tuple[Connector, dict[str, Any]]:
    from app.connectors.ctrader import CTraderConnector, CTraderSettings

    def renewed(access: str, refresh: str) -> None:
        vault.store(K.CTRADER_ACCESS_TOKEN, "renewed", access)
        vault.store(K.CTRADER_REFRESH_TOKEN, "renewed", refresh)

    demo = s["access"] == "demo"
    conn = CTraderConnector(
        CTraderSettings(demo=demo), client_id=_key(vault, K.CTRADER_CLIENT_ID),
        client_secret=_key(vault, K.CTRADER_CLIENT_SECRET), access_token=_key(vault, K.CTRADER_ACCESS_TOKEN),
        refresh_token=vault.latest(K.CTRADER_REFRESH_TOKEN), on_tokens=renewed,
    )  # fmt: skip
    await conn.connect()
    currency = (await conn.account()).currency
    return conn, _source("ctrader", f"ctrader-{s['access']}", f"cTrader · {'demo account' if demo else 'REAL money, read-only'}",
                         f"ctrader:{s['access']}", demo=demo, real=not demo, currency=currency)  # fmt: skip


async def _manual(s: dict[str, str], vault: Vault, home: Path) -> tuple[Connector, dict[str, Any]]:
    from app.connectors.manual import ManualConnector

    prices, _ = await (_crypto({"exchange": "binance", "market": "spot", "access": "prices"}, vault, home)
                       if s["prices"] == "crypto" else _deriv({}, vault, home))  # fmt: skip
    name = f"manual-{s['prices']}"
    folder = home / "platforms" / name
    folder.mkdir(parents=True, exist_ok=True)
    conn = ManualConnector(prices, folder / "manual.sqlite")
    if s["prices"] == "crypto" and not (conn.book.deals or conn.book.positions):
        conn.book.currency = "USDT"
    return conn, _source("manual", name, "Manual mode: you place the trades yourself", "manual",
                         currency=conn.book.currency)  # fmt: skip


EXCHANGES = {"binance": "Binance", "bybit": "Bybit", "okx": "OKX", "kucoin": "KuCoin", "kraken": "Kraken"}
NEED_PASSPHRASE = ("okx", "kucoin")
_WITH_KEY = ("access", ("testnet", "real"))

PLATFORMS: dict[str, Platform] = {
    p.id: p
    for p in (
        Platform(
            "deriv", "Live prices, no account",
            "Real prices for gold, forex, indices and crypto from Deriv's public connection. No sign-up, no key.",
            ("Nothing to set up: choose it and restart.",
             "You practise with pretend money on real prices. To trade at Deriv, connect its MetaTrader 5 account."),
            _deriv,
        ),
        Platform(
            "crypto", "Crypto exchange", "Coins against USDT: live prices without a key, or your own account.",
            ("Create an API key in the exchange's own settings. Switch on reading and trading only.",
             "Never switch on withdrawals: the app refuses a key that can withdraw.",
             "If the exchange offers it, allow the key only from your own internet address.",
             "Start with a testnet key: it trades pretend money."),
            _crypto,
            choices=(
                Choice("exchange", "Exchange", EXCHANGES),
                Choice("access", "Account", {"prices": "Live prices only, no key", "testnet": "Testnet (pretend money)",
                                             "real": "My account (real money, read-only)"}),
                Choice("market", "Market", {"spot": "Spot: buy and sell coins",
                                            "swap": "Perpetuals: can also sell short"}),
            ),
            secrets=(
                Secret(K.EXCHANGE_API_KEY, "API key", _WITH_KEY),
                Secret(K.EXCHANGE_API_SECRET, "API secret", _WITH_KEY),
                Secret(K.EXCHANGE_PASSPHRASE, "Passphrase (OKX and KuCoin)", ("exchange", NEED_PASSPHRASE), optional=True),
            ),
            watch=("BTC/USDT", "ETH/USDT", "SOL/USDT"),
        ),
        Platform(
            "mt4", "MetaTrader 4", "Your MetaTrader 4 account, through a small helper that runs on one of its charts.",
            ("Open MetaTrader 4 and log in to a demo account. The app never asks for your password.",
             "Press Test the connection: the app puts its helper, TradeBridge, into MetaTrader 4. Then restart MetaTrader.",
             "In Navigator open Expert Advisors and drag TradeBridge onto any chart. Tick Allow live trading, press OK, and "
             "switch on AutoTrading in the toolbar. It needs no DLLs.",
             "In the Account History tab, right-click and choose All History, so the app sees your past trades.",
             "Press Test the connection again."),
            _mt4,
            watch=("XAUUSD", "EURUSD", "GBPUSD"),
        ),
        Platform(
            "alpaca", "Alpaca (US shares)", "US shares and funds. A free paper account trades pretend money on real prices.",
            ("Open a free account at alpaca.markets. Paper trading needs no deposit.",
             "Choose the paper account there and create its API key. Paper and real accounts have different keys.",
             "Alpaca's keys cannot be limited, so a real key could also move money. The app has no code for that and opens a "
             "real account read-only, but keep to the paper key unless you need your real balance here.",
             "Free prices come from one exchange (IEX), so they can differ a little from your chart."),
            _alpaca,
            choices=(Choice("access", "Account", {"paper": "Paper account (pretend money)",
                                                  "real": "My account (real money, read-only)"}),),
            secrets=(Secret(K.ALPACA_KEY_ID, "Key ID"), Secret(K.ALPACA_SECRET, "Secret key")),
            watch=("SPY", "QQQ", "AAPL", "MSFT"),
        ),
        Platform(
            "ctrader", "cTrader", "Any broker that offers cTrader, through cTrader's own official connection.",
            ("Sign in at openapi.ctrader.com and add an application. cTrader checks it first, which can take a few days.",
             "Copy its client ID and secret. Under Playground, choose trading access and create a token for a demo account.",
             "The tokens can trade but never move money. With the refresh token the app renews them by itself."),
            _ctrader,
            choices=(Choice("access", "Account", {"demo": "Demo account (pretend money)",
                                                  "real": "My account (real money, read-only)"}),),
            secrets=(
                Secret(K.CTRADER_CLIENT_ID, "Client ID"), Secret(K.CTRADER_CLIENT_SECRET, "Client secret"),
                Secret(K.CTRADER_ACCESS_TOKEN, "Access token"),
                Secret(K.CTRADER_REFRESH_TOKEN, "Refresh token", optional=True),
            ),
            watch=("XAUUSD", "EURUSD", "GBPUSD"),
        ),
        Platform(
            "manual", "Any other platform (manual)",
            "The app works out the trade and the lot size, you place it in your own app and tick it off here.",
            ("After the restart, enter your balance and your broker's contract size in Trades.",
             "Set the mode to Approve: a trade you approve becomes a ticket to copy or scan with your phone.",
             "Nothing is sent anywhere: only you place trades."),
            _manual,
            choices=(Choice("prices", "Prices from", {"deriv": "Gold, forex, indices (Deriv's public prices)",
                                                      "crypto": "Crypto (Binance's public prices)"}),),
        ),
    )
}  # fmt: skip


async def connect(
    platform: str, given: Mapping[str, str], vault: Vault, home: Path, *, timeout: float = 60
) -> tuple[Connector, dict[str, Any]]:
    p = PLATFORMS[platform]
    return await asyncio.wait_for(p.connect(p.settings(given), vault, home), timeout)


async def test(platform: str, given: Mapping[str, str], vault: Vault, home: Path) -> dict[str, Any]:
    """Connect once and say in plain words what was found. Reads only; places nothing."""
    p = PLATFORMS[platform]
    missing = p.missing(p.settings(given), vault)
    if missing:
        return {"ok": False, "message": f"Still needed: {', '.join(missing)}."}
    conn: Connector | None = None
    try:
        conn, source = await connect(platform, given, vault, home)
        n = len(await conn.list_symbols())
        out: dict[str, Any] = {"ok": True, "label": source["label"], "markets": n}
        if has_account(conn):
            acct = await conn.account()
            out |= {"balance": str(acct.balance), "currency": acct.currency}
        return out
    except TimeoutError:
        return {"ok": False, "message": f"{p.name} did not answer in time. Check your internet connection."}
    except (ConnectorError, ValueError) as e:
        return {"ok": False, "message": str(e)}
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                await conn.disconnect()


def has_account(conn: Connector) -> bool:
    return Capability.TRADING in conn.capabilities or Capability.ACCOUNT_HISTORY in conn.capabilities


def describe(vault: Vault) -> list[dict[str, Any]]:
    """For the setup screens. Says which keys are saved, never what they are."""
    have = {r.kind: r.hint for r in vault.refs()}

    def cond(c: tuple[str, tuple[str, ...]] | None) -> dict[str, Any] | None:
        return None if c is None else {"key": c[0], "values": list(c[1])}

    return [
        {
            "id": p.id, "name": p.name, "about": p.about, "steps": list(p.steps),
            "choices": [{"key": c.key, "label": c.label, "only_if": cond(c.only_if),
                         "options": [{"value": v, "label": t} for v, t in c.options.items()]} for c in p.choices],
            "secrets": [{"kind": s.kind.value, "label": s.label, "only_if": cond(s.only_if), "optional": s.optional,
                         "saved": have.get(s.kind)} for s in p.secrets],
        }
        for p in PLATFORMS.values()
    ]  # fmt: skip
