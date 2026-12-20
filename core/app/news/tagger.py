"""Headline tagger (T08 part C, step 10): which watched markets a headline is about, what kind of news it is,
how important, and the typical reaction.

Two ways, same output:
- **Claude Haiku** (``claude-haiku-5-5``) with the user's own API key, strict JSON through structured outputs.
  Only the headline, its source and the watched-market list are sent: never an account id, balance, position
  or anything else about the user (tested). Batches of 20, cached by URL hash, with a daily cost cap.
- **Keyword rules**: always available; used when there is no key, the cap is reached, or the call fails.

The direction hint is the *typical reaction* to this kind of news. It is not a prediction, the UI says so, and the
tags never create orders: they are context for the user and features for the strategies.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from pydantic import Field, ValidationError

from app.domain import canonical_symbol
from app.domain.base import DomainModel

from .headlines import Headline

MODEL = "claude-haiku-5-5"
PRICE_IN, PRICE_OUT = 0.10 / 1e6, 0.50 / 1e6  # USD per token, prompts under 100K tokens
BATCH = 20


class Category(StrEnum):
    CENTRAL_BANK = "central_bank"
    MACRO_DATA = "macro_data"
    GEOPOLITICS = "geopolitics"
    CRYPTO_HACK = "crypto_hack"
    CRYPTO_REGULATION = "crypto_regulation"
    ETF = "etf"
    COMPANY = "company"
    OTHER = "other"


class Direction(StrEnum):
    UP = "up"
    DOWN = "down"
    UNCLEAR = "unclear"


class Novelty(StrEnum):
    NEW = "new"
    UPDATE = "update"
    REPEAT = "repeat"


class AssetHint(DomainModel):
    asset: str
    direction: Direction


class Tag(DomainModel):
    assets: list[str]
    category: Category
    importance: int = Field(ge=1, le=5)
    direction_hint: list[AssetHint]
    novelty: Novelty
    one_line_explanation: str = Field(max_length=300)
    method: str = "keywords"  # or "claude"


# ---------------------------------------------------------------- keyword rules

_CCY: dict[str, str] = {
    "USD": r"\bfed\b|fomc|powell|federal reserve|\bu\.?s\.?\b|united states|american|treasur|non-?farm|payrolls"
           r"|jobless claims|dollar|wall street|white house",
    "EUR": r"\becb\b|lagarde|euro ?zone|euro area|\beuro\b|german|france|french|italy|italian|\bbund",
    "GBP": r"\bboe\b|bank of england|bailey|\bu\.?k\.?\b|britain|british|sterling|\bpound\b|\bgilts?\b",
    "JPY": r"\bboj\b|bank of japan|ueda|japan|\byen\b",
    "CHF": r"\bsnb\b|swiss|\bfranc\b",
    "CAD": r"bank of canada|\bboc\b|canada|canadian|loonie",
    "AUD": r"\brba\b|reserve bank of australia|australia|aussie",
    "NZD": r"\brbnz\b|new zealand|\bkiwi\b",
}  # fmt: skip
_INSTR: dict[str, str] = {
    "XAUUSD": r"\bgold\b|bullion|\bxau",
    "XAGUSD": r"\bsilver\b",
    "USOIL": r"\boil\b|crude|opec|brent|\bwti\b",
    "BTCUSD": r"bitcoin|\bbtc\b|crypto|digital asset",
    "ETHUSD": r"ethereum|\beth\b|\bether\b",
    "US30": r"\bdow\b|wall street|u\.?s\.? stocks",
    "NAS100": r"nasdaq|tech stocks|wall street",
    "US500": r"s&p|wall street|u\.?s\.? stocks",
    "GER40": r"\bdax\b",
    "UK100": r"\bftse\b",
    "JP225": r"nikkei",
}
_INDEX_CCY = {"USD": {"US30", "NAS100", "US500"}, "EUR": {"GER40"}, "GBP": {"UK100"}, "JPY": {"JP225"},
              "AUD": {"AUS200"}}  # fmt: skip
_CRYPTO = (
    r"bitcoin|\bbtc\b|crypto|ethereum|\beth\b|token|stablecoin|blockchain|defi|exchange hack|binance|coinbase"
)
_CAT: list[tuple[Category, str]] = [
    (Category.CRYPTO_HACK, r"\bhack|exploit|stolen|drained|breach|heist"),
    (Category.ETF, r"\betfs?\b"),
    (Category.CRYPTO_REGULATION, r"\bsec\b|regulat|\bban\b|bans|lawsuit|licen[cs]e|\bmica\b|stablecoin (bill|law)|crackdown"),
    (Category.CENTRAL_BANK, r"\bfed\b|fomc|\becb\b|\bboe\b|\bboj\b|\bsnb\b|\brba\b|\brbnz\b|\bboc\b|central bank|"
                            r"bank of (england|japan|canada)|federal reserve|reserve bank|rate decision|policy rate|"
                            r"interest rates?|monetary policy|powell|lagarde|bailey|ueda|macklem|rate (hike|cut)"),
    (Category.MACRO_DATA, r"\bcpi\b|inflation|payrolls|non-?farm|unemployment|jobless|\bgdp\b|\bpmi\b|retail sales|"
                          r"industrial production|trade (balance|deficit|surplus)|consumer confidence|\bppi\b|"
                          r"housing starts|durable goods|\bism\b|employment change|wage growth|jobs report|"
                          r"consumer prices|job openings|\bjolts\b|import prices|consumer sentiment|\bifo\b|"
                          r"\bexports\b|economy (grows|contracts|shrinks|expands)"),
    (Category.GEOPOLITICS, r"\bwar\b|missile|airstrike|\bstrikes?\b|attack|invasion|invade|troops|sanction|tariff|"
                           r"ceasefire|truce|conflict|military|nuclear|drone|\bcoup\b|terror|blockade|fighting|"
                           r"exchange fire|geopolitic|tensions"),
    (Category.COMPANY, r"earnings|revenue|profit|\bshares\b|\bipo\b|merger|acquisition|\bceo\b|guidance|quarterly"),
]  # fmt: skip
_DECISION = r"raises|raised|hikes|hiked|cuts|cut rates|lowers|lowered|holds|keeps|leaves|maintains|decision|" \
            r"basis points|\bbps\b|policy rate|unchanged"  # fmt: skip
_HAWK = (
    r"raises|raised|hikes?|hiked|hawkish|tighten|higher for longer|increase[sd]? (its|the) (target|policy)"
)
_DOVE = r"\bcuts?\b|lowers|lowered|dovish|easing|stimulus|reduce[sd]? (its|the) (target|policy)"
_UP = r"rises|rose|jumps|jumped|beats|surges|hotter|higher than expected|stronger|accelerat|climbs|unexpectedly rose"
_DOWN = r"falls|fell|drops|dropped|misses|cooler|weaker|lower than expected|plunges|slows|slowed|declines|contract"
_NEGATIVE = r"unemployment|jobless|claims"
_ESCALATE = (r"\bwar\b|missile|airstrike|\bstrikes?\b|attack|invasion|invade|troops|nuclear|drone|blockade|"
             r"military|drills|fighting|exchange fire|tensions escalate|conflict")  # fmt: skip


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE) is not None


def _ccy_hits(canon: str, ccy: str) -> bool:
    if canon.startswith(("BTC", "ETH")):
        return False  # crypto is tied to a headline only by crypto words or the provider's tickers
    if (
        re.fullmatch(r"[A-Z]{6}", canon)
        and canon not in ("XAUUSD", "XAGUSD")
        and ccy in (canon[:3], canon[3:])
    ):
        return True
    if ccy == "USD" and canon in ("XAUUSD", "XAGUSD"):
        return True
    return canon in _INDEX_CCY.get(ccy, set())


def keyword_tag(h: Headline, watched: Sequence[str]) -> Tag:
    text = f"{h.title} {h.summary[:200]}".lower()
    canon = {canonical_symbol(w): w for w in watched}
    cat = Category.OTHER
    for cand, pat in _CAT:
        if cand in (Category.CRYPTO_HACK, Category.CRYPTO_REGULATION) and not _has(_CRYPTO, text):
            continue
        if cand is Category.ETF and not _has(_CRYPTO + r"|gold|bullion", text):
            continue
        if _has(pat, text):
            cat = cand
            break
    if cat is Category.OTHER and h.source in ("Fed", "Fed speeches", "ECB", "BoE", "BoJ", "SNB", "BoC"):
        cat = Category.CENTRAL_BANK  # anything a central bank publishes
    ccys = [c for c, pat in _CCY.items() if _has(pat, text)]
    foreign = r"china|chinese|india|brazil|mexico|korea|turkey|russia|swiss|sweden|norway"
    src_ccy = {"Fed": "USD", "Fed speeches": "USD", "ECB": "EUR", "BoE": "GBP", "BoJ": "JPY", "SNB": "CHF",
               "BoC": "CAD"}.get(h.source)  # fmt: skip
    if (
        not ccys
        and not src_ccy
        and cat in (Category.MACRO_DATA, Category.CENTRAL_BANK)
        and not _has(foreign, text)
    ):
        ccys = [
            "USD"
        ]  # "Core CPI jumps ..." with no country named: wire services mean the US (not a bank's own feed)
    if src_ccy:
        ccys = [*ccys, src_ccy]
    assets: list[str] = []
    for c in dict.fromkeys(ccys):
        assets += [k for k in canon if _ccy_hits(k, c)]
    for k, pat in _INSTR.items():
        if k in canon and _has(pat, text):
            assets.append(k)
    for s in h.symbols:  # tickers the provider attached
        k = canonical_symbol(s if len(s) > 4 else s + "USD")
        if k in canon:
            assets.append(k)
    if cat in (Category.CRYPTO_HACK, Category.CRYPTO_REGULATION) or (
        cat is Category.ETF and _has(_CRYPTO, text)
    ):
        assets += [k for k in canon if k.startswith(("BTC", "ETH"))]
    assets = list(dict.fromkeys(assets))

    hints: dict[str, Direction] = {}
    imp = 1
    if cat is Category.CENTRAL_BANK:
        decision = _has(_DECISION, text)
        imp = (
            5
            if decision and _has(r"rate|basis points|bps|policy", text)
            else 3
            if _has(r"inflation|rates?|policy|outlook|minutes|speech|testimony|economy|remarks", text)
            else 1
        )
        bank_ccys = list(dict.fromkeys([*([src_ccy] if src_ccy else []), *ccys]))[:1]
        move = Direction.UP if _has(_HAWK, text) else Direction.DOWN if _has(_DOVE, text) else None
        if move is not None and bank_ccys:
            c = bank_ccys[0]
            for k in assets:
                if re.fullmatch(r"[A-Z]{6}", k) and k not in ("XAUUSD", "XAGUSD"):
                    up = (k[:3] == c) == (move is Direction.UP)
                    hints[k] = Direction.UP if up else Direction.DOWN
                elif k in ("XAUUSD", "XAGUSD") and c == "USD":
                    hints[k] = Direction.DOWN if move is Direction.UP else Direction.UP
    elif cat is Category.MACRO_DATA:
        imp = 4 if _has(r"\bcpi\b|inflation|payrolls|non-?farm|\bgdp\b|jobs report", text) else 3
        if _has(r"surprise|unexpected|record|hottest|biggest|plunges|surges", text):
            imp = min(5, imp + 1)
        up, down = _has(_UP, text), _has(_DOWN, text)
        if up != down and ccys:
            good = up != _has(_NEGATIVE, text)  # higher unemployment is bad for the currency
            c = ccys[0]
            for k in assets:
                if re.fullmatch(r"[A-Z]{6}", k) and k not in ("XAUUSD", "XAGUSD"):
                    hints[k] = Direction.UP if (k[:3] == c) == good else Direction.DOWN
    elif cat is Category.GEOPOLITICS:
        escalate = _has(_ESCALATE, text) and not _has(r"ceasefire|truce|peace", text)
        imp = 4 if escalate else 3
        if _has(r"tariff|trade war", text):
            assets += [k for k in ("US30", "NAS100", "US500") if k in canon and k not in assets]
        for k in canon:
            if k in ("XAUUSD", "USOIL") and (escalate or _has(r"ceasefire|truce|peace", text)):
                if k not in assets:
                    assets.append(k)
                hints[k] = Direction.UP if escalate else Direction.DOWN
    elif cat is Category.CRYPTO_HACK:
        imp = 4
        hints.update({k: Direction.DOWN for k in assets if k.startswith(("BTC", "ETH"))})
    elif cat is Category.CRYPTO_REGULATION:
        imp = 3
        if _has(r"\bban\b|bans|lawsuit|sues|crackdown|charges", text):
            hints.update({k: Direction.DOWN for k in assets if k.startswith(("BTC", "ETH"))})
    elif cat is Category.ETF:
        imp = 4 if _has(r"approv|reject|denie", text) else 3
        if _has(r"approv|inflows", text):
            hints.update({k: Direction.UP for k in assets})
    elif cat is Category.COMPANY:
        imp = 2
        oil = _has(_INSTR["USOIL"] + r"|exxon|chevron|shell|\bbp\b|shale|refin", text)
        extra = ["USOIL"] if oil else ["US30", "NAS100", "US500"]  # big US companies move the US indices
        assets += [k for k in extra if k in canon and k not in assets]
    novelty = Novelty.UPDATE if _has(r"\bupdate|updated|again|second|follow-up|latest", text) else Novelty.NEW
    return Tag(assets=assets, category=cat, importance=imp,
               direction_hint=[AssetHint(asset=a, direction=hints.get(a, Direction.UNCLEAR)) for a in assets],
               novelty=novelty, one_line_explanation=_explain(cat, assets, hints)[:300], method="keywords")  # fmt: skip


def _explain(cat: Category, assets: list[str], hints: dict[str, Direction]) -> str:
    what = {Category.CENTRAL_BANK: "Central-bank news", Category.MACRO_DATA: "Economic data",
            Category.GEOPOLITICS: "Geopolitical news", Category.CRYPTO_HACK: "A crypto hack",
            Category.CRYPTO_REGULATION: "Crypto regulation news", Category.ETF: "ETF news",
            Category.COMPANY: "Company news", Category.OTHER: "News"}[cat]  # fmt: skip
    if not assets:
        return f"{what}; none of your markets is directly named."
    moves = [
        f"{a} {'up' if d is Direction.UP else 'down'}" for a, d in hints.items() if d is not Direction.UNCLEAR
    ]
    tail = f"; typical reaction: {', '.join(moves)}" if moves else ""
    return f"{what} for {', '.join(assets)}{tail}."


# ---------------------------------------------------------------- Claude


SYSTEM = (
    "You tag financial news headlines for a personal trading app. For each headline, say which of the user's "
    "watched markets it is about (use only names from watched_assets; an empty list if none), the category, "
    "importance from 1 (noise) to 5 (moves markets now: rate decisions, a major data surprise, war, a large hack), "
    "the typical market reaction per asset (up, down or unclear; this is how such news usually lands, not a "
    "prediction; say unclear when unsure), whether it is new, an update to an earlier story or a repeat, and one "
    "plain-English line for a beginner (under 200 characters). Return one item per headline, with its index i."
)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "i": {"type": "integer"},
            "assets": {"type": "array", "items": {"type": "string"}},
            "category": {"type": "string", "enum": [c.value for c in Category]},
            "importance": {"type": "integer", "enum": [1, 2, 3, 4, 5]},
            "direction_hint": {"type": "array", "items": {
                "type": "object",
                "properties": {"asset": {"type": "string"},
                               "direction": {"type": "string", "enum": [d.value for d in Direction]}},
                "required": ["asset", "direction"], "additionalProperties": False}},
            "novelty": {"type": "string", "enum": [n.value for n in Novelty]},
            "one_line_explanation": {"type": "string"},
        },
        "required": ["i", "assets", "category", "importance", "direction_hint", "novelty", "one_line_explanation"],
        "additionalProperties": False}}},
    "required": ["items"],
    "additionalProperties": False,
}  # fmt: skip


def llm_payload(headlines: Sequence[Headline], watched: Sequence[str]) -> dict[str, Any]:
    """Exactly what is sent: the watched-market names and each headline's title and source. Nothing else."""
    return {"watched_assets": sorted({canonical_symbol(w) for w in watched}),
            "headlines": [{"i": i, "title": h.title[:300], "source": h.source[:60]} for i, h in enumerate(headlines)]}  # fmt: skip


class LlmError(Exception):
    pass


class Completer(Protocol):
    def __call__(self, system: str, user: str, schema: dict[str, Any]) -> tuple[str, int, int]:
        """Returns (JSON text, input tokens, output tokens). Raises LlmError."""
        ...


def anthropic_completer(api_key: str, model: str = MODEL) -> Completer:
    """The real call, through the official SDK (``pip install anthropic``; optional extra ``news``)."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key, max_retries=2, timeout=60.0)

    def complete(system: str, user: str, schema: dict[str, Any]) -> tuple[str, int, int]:
        try:
            r = client.messages.create(
                model=model, max_tokens=8000, system=system, messages=[{"role": "user", "content": user}],
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
            )  # fmt: skip
        except anthropic.AuthenticationError as e:
            raise LlmError("The Anthropic API key was refused") from e
        except anthropic.RateLimitError as e:
            raise LlmError("Rate limited by the Anthropic API") from e
        except anthropic.APIStatusError as e:
            raise LlmError(f"Anthropic API error {e.status_code}") from e
        except anthropic.APIConnectionError as e:
            raise LlmError("Could not reach the Anthropic API") from e
        if r.stop_reason != "end_turn":
            raise LlmError(f"Tagging stopped early ({r.stop_reason})")
        text = next((b.text for b in r.content if b.type == "text"), "")
        return text, r.usage.input_tokens, r.usage.output_tokens

    return complete


def parse_llm(text: str, n: int, watched: Sequence[str]) -> list[Tag]:
    """Validate the model's JSON strictly; raise LlmError if anything is off (the caller falls back)."""
    try:
        items = json.loads(text)["items"]
    except (ValueError, KeyError, TypeError) as e:
        raise LlmError("Tagging answer was not valid JSON") from e
    allowed = {canonical_symbol(w) for w in watched}
    by_i: dict[int, Tag] = {}
    for it in items:
        try:
            i = int(it.pop("i"))
            tag = Tag.model_validate(it | {"method": "claude"})
        except (ValueError, KeyError, TypeError, ValidationError) as e:
            raise LlmError("Tagging answer did not match the schema") from e
        assets = [a for a in dict.fromkeys(canonical_symbol(a) for a in tag.assets) if a in allowed]
        hints = [x.model_copy(update={"asset": canonical_symbol(x.asset)}) for x in tag.direction_hint
                 if canonical_symbol(x.asset) in assets]  # fmt: skip
        by_i[i] = tag.model_copy(update={"assets": assets, "direction_hint": hints})
    if set(by_i) != set(range(n)):
        raise LlmError("Tagging answer skipped some headlines")
    return [by_i[i] for i in range(n)]


# ---------------------------------------------------------------- the tagger


@dataclass
class HeadlineTagger:
    """Cache → Claude (if a key is set and today's spend is under the cap) → keyword rules."""

    db_path: Path | str = ":memory:"
    completer: Completer | None = None
    daily_cap_usd: float = 0.20
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    last_error: str = ""
    _db: sqlite3.Connection = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._db = sqlite3.connect(str(self.db_path), check_same_thread=False)
        with self._db:
            self._db.execute("create table if not exists tags (id text primary key, body text, at text)")
            self._db.execute("create table if not exists llm_spend (day text primary key, usd real)")

    @property
    def mode(self) -> str:
        return "Claude Haiku" if self.completer is not None else "keyword rules"

    def spent_today(self) -> float:
        row = self._db.execute(
            "select usd from llm_spend where day = ?", (self.clock().date().isoformat(),)
        ).fetchone()
        return float(row[0]) if row else 0.0

    def _spend(self, usd: float) -> None:
        day = self.clock().date().isoformat()
        with self._db:
            self._db.execute("insert into llm_spend values (?, ?) on conflict(day) do update set usd = usd + ?",
                             (day, usd, usd))  # fmt: skip

    def cached(self, h: Headline) -> Tag | None:
        row = self._db.execute("select body from tags where id = ?", (h.id,)).fetchone()
        return Tag.model_validate_json(row[0]) if row else None

    def tag(self, headlines: Sequence[Headline], watched: Sequence[str]) -> list[Tag]:
        out: dict[str, Tag] = {}
        todo = []
        for h in headlines:
            c = self.cached(h)
            if c is not None:
                out[h.id] = c
            else:
                todo.append(h)
        for k in range(0, len(todo), BATCH):
            batch = todo[k : k + BATCH]
            tags = self._llm(batch, watched) or [keyword_tag(h, watched) for h in batch]
            with self._db:
                for h, t in zip(batch, tags, strict=True):
                    out[h.id] = t
                    self._db.execute("insert or replace into tags values (?, ?, ?)",
                                     (h.id, t.model_dump_json(), self.clock().isoformat()))  # fmt: skip
        return [out[h.id] for h in headlines]

    def _llm(self, batch: Sequence[Headline], watched: Sequence[str]) -> list[Tag] | None:
        if self.completer is None:
            return None
        user = json.dumps(llm_payload(batch, watched))
        estimate = (len(SYSTEM) + len(user)) / 3 * PRICE_IN + 120 * len(batch) * PRICE_OUT
        if self.spent_today() + estimate > self.daily_cap_usd:
            self.last_error = (
                f"Daily AI tagging budget (${self.daily_cap_usd:.2f}) reached: using keyword rules"
            )
            return None
        try:
            text, tin, tout = self.completer(SYSTEM, user, SCHEMA)
            self._spend(tin * PRICE_IN + tout * PRICE_OUT)
            tags = parse_llm(text, len(batch), watched)
        except LlmError as e:
            self.last_error = f"{e}: using keyword rules"
            return None
        except Exception as e:  # anything unexpected: never break the news feed over the optional AI step
            self.last_error = f"AI tagging failed ({type(e).__name__}): using keyword rules"
            return None
        self.last_error = ""
        return tags
