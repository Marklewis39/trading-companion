"""Which instruments an event's currency moves. Configurable; defaults below.

USD events move every USD pair, gold/silver, oil, US indices and (through risk sentiment) BTC/crypto.
EUR events move EUR pairs and GER40; GBP events GBP pairs and UK100; JPY events JPY pairs and JP225; and so on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.domain import canonical_symbol

_DEFAULT_EXTRA: dict[str, set[str]] = {
    "USD": {"XAUUSD", "XAGUSD", "USOIL", "UKOIL", "US30", "NAS100", "US500", "CRYPTO"},
    "EUR": {"GER40"},
    "GBP": {"UK100"},
    "JPY": {"JP225"},
    "AUD": {"AUS200"},
}


@dataclass
class InstrumentMap:
    extra: dict[str, set[str]] = field(default_factory=lambda: {k: set(v) for k, v in _DEFAULT_EXTRA.items()})
    crypto_follows_usd: bool = True

    def affects(self, currency: str, symbol: str) -> bool:
        canon = canonical_symbol(symbol)
        if "/" in symbol or canon.endswith(("USDT", "USDC")) or canon.startswith(("BTC", "ETH")):
            return self.crypto_follows_usd and currency == "USD" and "CRYPTO" in self.extra.get("USD", set())
        if canon in self.extra.get(currency, set()):
            return True
        if re.fullmatch(r"[A-Z]{6}", canon):
            return currency in (canon[:3], canon[3:])
        return False
