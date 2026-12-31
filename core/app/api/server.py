"""Local REST + WebSocket API (T21): the only way the desktop app and the browser extension reach the core.

Security:
- bound to 127.0.0.1 only, on a random free port; never 0.0.0.0 (anyone on the same Wi-Fi could trade);
- every request needs a bearer token; scopes decide what it may do (extension: read, approve, simulate, stop);
- ``Host`` must be the loopback address (blocks DNS-rebinding attacks from websites);
- requests from any browser ``Origin`` other than the app and the paired extension are refused (CSRF);
- request bodies capped at 64 KiB, approve / kill / pairing rate-limited, errors in one structured shape;
- logs hold method, path, status and caller name only — never headers, bodies or tokens;
- secrets are write-only: no endpoint returns one.
"""

# no `from __future__ import annotations`: FastAPI must resolve the local Read/Approve/... aliases at runtime
import asyncio
import base64
import contextlib
import json
import logging
import socket
import sys
from collections import defaultdict
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, Field
from starlette.types import ASGIApp, Receive, Scope, Send

from app.autopilot import Autopilot
from app.backup import BackupError
from app.coach import LearnStore, coach_report, glossary, grade, lesson
from app.coach import flags as coach_flags
from app.connectors.base import Connector
from app.connectors.errors import ConnectorError, RateLimited
from app.copytrade.copier import Copy, CopyError
from app.copytrade.copier import view as copy_view
from app.copytrade.sizing import CopySettings
from app.copytrade.store import brief
from app.domain import AutonomyLevel, RiskSettings, Timeframe, TradePlanRequest
from app.execution import AutoLockedError, ExecutionEngine, OrderState
from app.execution.management import Action
from app.golive import GoLive
from app.journal import AuditLog, AuditType, TradeJournal, weekly_review
from app.news.monitor import NewsSettings
from app.planner.goal import Objective, UserGoal
from app.platforms import PLATFORMS
from app.platforms import describe as describe_platforms
from app.platforms import test as test_connection
from app.risk import TradeRequest
from app.risk.killswitch import kill_switch
from app.strategies import TEMPLATES, catalog, compile_plan

from . import dashboard, golive_routes, manual_routes, newsfeed, system
from .alerts import PhoneAlerts
from .auth import EXTENSION_ID, EXTENSION_SCOPES, Auth, Principal, RateLimiter
from .auth import Scope as S
from .events import STREAM_KINDS, EventBus
from .feed import FeedStats
from .glue import PlanError, PlanService
from .setup import (
    BEGINNER_EARLY_PHRASE,
    BEGINNER_PAPER_DAYS,
    DEFAULT_RISK,
    GO_LIVE_PHRASE,
    SKILL_LABEL,
    TIMEFRAME_FOR_CHECKS,
    SetupStore,
    bars_for_check,
    cent_account_hint,
    small_account_check,
)
from .setup import watchlist as watchlist_for
from .vault import CredentialKind, Vault

log = logging.getLogger("app.api")
MAX_BODY = 64 * 1024
MAX_UPLOAD = 28_000_000  # a 20 MB trade history in base64 (T18), on its own path only
UPLOAD_PATH = "/v1/copy/traders:import"
RESTORE_PATH = "/v1/system/restore"
UPLOADS = frozenset({UPLOAD_PATH, RESTORE_PATH})
LOOPBACK = "127.0.0.1"
APP_ORIGINS = frozenset({"tauri://localhost", "http://tauri.localhost", "https://tauri.localhost"})


# ---------------------------------------------------------------- core wiring


@dataclass
class CoreServices:
    engine: ExecutionEngine
    journal: TradeJournal
    audit: AuditLog
    vault: Vault
    bus: EventBus = field(default_factory=EventBus)
    plans: PlanService | None = None  # Trade Planner on live data + panel summaries (T29)
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    setup: SetupStore | None = None  # onboarding answers (T23)
    feed: FeedStats = field(default_factory=FeedStats)  # how fresh the live prices are
    learn: LearnStore | None = (
        None  # lessons, quizzes and challenges (T30); made on first use in the data folder
    )
    home: Path | None = None  # the main data folder (T25: backups, crash reports)
    check: dict[str, Any] | None = None  # the last system check (T25)
    golive: GoLive | None = None  # T26: the checklist before real money
    alerts: PhoneAlerts | None = None  # messages to the user's phone
    autopilot: Autopilot | None = None  # strategies that run by themselves
    # where prices come from: {"kind": "mt5"|"demo", "label": ..., "demo": bool, "real": bool, "error": ...}
    source: dict[str, Any] = field(default_factory=lambda: {"kind": "demo", "label": "Practice prices"})

    def __post_init__(self) -> None:
        audit = self.audit
        bus = self.bus

        def audit_and_stream(event: str, data: dict[str, Any]) -> None:
            audit(event, data)
            if self.alerts is not None:
                self.alerts.event(event, data)
            kind = STREAM_KINDS.get(event)
            if kind:
                bus.publish(kind, {"event": event} | audit.clean(data))

        self.engine.audit = audit_and_stream
        self.engine.journal = self.journal
        self.vault._on_store = audit.add_secret

    def connector(self, venue: str) -> Connector:
        if venue == "paper":
            return self.engine.paper
        if venue == "live":
            if self.engine.live is None:
                raise HTTPException(404, "No live account connected")
            return self.engine.live
        raise HTTPException(422, "venue must be 'live' or 'paper'")

    def default_venue(self) -> str:
        return "live" if self.engine.live is not None else "paper"


# ---------------------------------------------------------------- ASGI guard (Host, Origin, body size)


class Guard:
    """Runs before routing for HTTP and WebSocket: checks Host and Origin, caps body size, answers CORS."""

    def __init__(self, app: ASGIApp, *, hosts: set[str], origins: set[str],
                 pairing: Callable[[str], bool] = lambda _: False) -> None:  # fmt: skip
        self.app, self.hosts, self.origins, self.pairing = app, hosts, origins, pairing

    def _allowed(self, origin: str, path: str) -> bool:
        # an extension that is being paired is not known yet: it may send its code, and nothing else
        return origin in self.origins or (
            path == "/v1/pairing/complete" and self.pairing(origin.removeprefix("chrome-extension://"))
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        host, origin = headers.get("host", ""), headers.get("origin")
        if host not in self.hosts:
            await self._deny(scope, send, 403, "bad_host", "Requests must come to the local address")
            return
        if origin is not None and not self._allowed(origin, scope["path"]):
            await self._deny(scope, send, 403, "bad_origin", "This website may not use the trading API")
            return
        if scope["type"] == "http":
            if scope["method"] == "OPTIONS":  # CORS pre-flight from an allowed origin
                await self._preflight(send, origin)
                return
            length = headers.get("content-length")
            limit = MAX_UPLOAD if scope["path"] in UPLOADS else MAX_BODY
            if scope["method"] in ("POST", "PUT", "PATCH"):
                if "chunked" in headers.get("transfer-encoding", ""):
                    await self._deny(scope, send, 411, "length_required", "Send a Content-Length")
                    return
                if length is not None and (not length.isdigit() or int(length) > limit):
                    await self._deny(scope, send, 413, "too_large", "Request is too large")
                    return
            if origin is not None:
                send = self._with_cors(send, origin)
        await self.app(scope, receive, send)

    @staticmethod
    def _with_cors(send: Send, origin: str) -> Send:
        async def wrapped(message: Any) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                message["headers"] = [
                    *message["headers"],
                    (b"access-control-allow-origin", origin.encode()),
                    (b"vary", b"Origin"),
                ]
            await send(message)

        return wrapped

    @staticmethod
    async def _preflight(send: Send, origin: str | None) -> None:
        headers = [(b"access-control-allow-methods", b"GET, POST, PUT, DELETE"),
                   (b"access-control-allow-headers", b"Authorization, Content-Type"),
                   (b"access-control-max-age", b"600")]  # fmt: skip
        if origin:
            headers.append((b"access-control-allow-origin", origin.encode()))
        await send({"type": "http.response.start", "status": 204, "headers": headers})
        await send({"type": "http.response.body", "body": b""})

    @staticmethod
    async def _deny(scope: Scope, send: Send, status: int, code: str, message: str) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4403})
            return
        body = json.dumps({"error": {"code": code, "message": message}}).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})  # fmt: skip
        await send({"type": "http.response.body", "body": body})


# ---------------------------------------------------------------- request bodies


class ApprovalNote(BaseModel):
    note: str = Field(default="", max_length=200)


class QuizBody(BaseModel):
    answers: list[int] = Field(max_length=20)


class SettingsBody(BaseModel):
    settings: RiskSettings


class ResumeBody(BaseModel):
    reviewed: bool = Field(
        default=False, description="After a drawdown pause: the user looked at the results"
    )


class PermissionBody(BaseModel):
    level: AutonomyLevel
    strategy_id: str | None = Field(default=None, max_length=40)
    typed_phrase: str | None = Field(default=None, max_length=60)
    go_live_phrase: str | None = Field(default=None, max_length=60)  # "I ACCEPT THE RISK" for real money


class SetupBody(BaseModel):
    """Onboarding answers; only the fields sent are changed."""

    risk_statement_accepted: bool | None = None
    experience: str | None = Field(default=None, pattern="^(new|some|experienced)$")
    check_frequency: str | None = Field(default=None, pattern="^(daily|few|often)$")
    markets: list[str] | None = Field(default=None, max_length=5)
    risk_capital_ok: bool | None = None
    platform: str | None = Field(default=None, max_length=20)
    platform_settings: dict[str, str] | None = Field(default=None, max_length=10)
    mt5_terminal: str | None = Field(default=None, max_length=400)
    trading_plan: dict[str, Any] | None = Field(default=None, max_length=10)  # {} removes the plan
    done: bool | None = None


class PlatformTest(BaseModel):
    platform: str = Field(max_length=20)
    settings: dict[str, str] = Field(default_factory=dict, max_length=10)


class SendPlan(BaseModel):
    paper: bool = True
    confirmed: bool = False


class KillBody(BaseModel):
    close_positions: bool = True


class StopBody(BaseModel):
    stop: Decimal = Field(gt=0)


class NoteBody(BaseModel):
    text: str = Field(max_length=2000)


class CredentialBody(BaseModel):
    kind: CredentialKind
    label: str = Field(max_length=60)
    value: str = Field(min_length=8, max_length=4096)


class PairStart(BaseModel):
    extension_id: str = Field(pattern=r"^[a-p]{32}$")  # Chrome extension id format


class PairComplete(PairStart):
    code: str = Field(pattern=r"^\d{6}$")


# ---------------------------------------------------------------- app factory


class GoalBody(BaseModel):
    capital: Decimal = Field(gt=0)
    target: float = Field(gt=0, le=10, description="Profit target as a fraction: 0.2 = +20%")
    horizon_days: int = Field(ge=1, le=3650)
    max_loss: float = Field(gt=0, lt=1, description="Account loss limit as a fraction: 0.1 = -10%")
    objective: Objective = Objective.BEST_BALANCE
    strategies: list[str] = Field(min_length=1, max_length=8)
    risk_cap: float = Field(default=0.02, gt=0, le=0.02)
    precise: bool = False


class TraderBody(BaseModel):
    name: str = Field(min_length=1, max_length=60, description="Your own label for this trader")
    start_balance: float | None = Field(default=None, gt=0, description="Only when the history lacks it")
    screened: int = Field(
        default=1, ge=1, le=100_000, description="How many traders you looked at before this one"
    )


class CopyBody(BaseModel):
    name: str = Field(min_length=1, max_length=60, description="Your own label for this trader")
    screened: int = Field(default=1, ge=1, le=100_000)
    accept_unproven: bool = Field(default=False, description="Follow a trader rated Watch anyway")
    settings: CopySettings = Field(default_factory=CopySettings)


class StopCopyBody(BaseModel):
    close: bool = Field(description="Close our copies now; false leaves them open with their stops")


class RestoreBody(BaseModel):
    content: str = Field(min_length=4, max_length=MAX_UPLOAD, description="The backup zip, base64")


class TraderFileBody(TraderBody):
    content: str = Field(min_length=4, max_length=MAX_UPLOAD, description="The file, base64")


class TrainBody(BaseModel):
    strategy: str = Field(description="Library id, e.g. s1_turtle")
    symbols: list[str] = Field(min_length=1, max_length=12)
    timeframes: list[Timeframe] = Field(default_factory=lambda: [Timeframe.D1, Timeframe.H4], min_length=1)
    years: float | None = Field(default=None, gt=0, le=30)


class ValidationBody(BaseModel):
    strategy: str = Field(description="Library id, e.g. s1_turtle")
    symbols: list[str] = Field(min_length=1, max_length=5)
    timeframe: Timeframe = Timeframe.D1
    years: float | None = Field(
        default=None, gt=0, le=30, description="None: as much as the timeframe allows (15 years on D1)"
    )


class BacktestBody(BaseModel):
    strategy: str = Field(description="Library id, e.g. s1_turtle")
    symbols: list[str] = Field(min_length=1, max_length=5)
    timeframe: Timeframe = Timeframe.D1
    years: float | None = Field(
        default=None, gt=0, le=20, description="None: a sensible default per timeframe"
    )
    balance: Decimal | None = Field(default=None, gt=0, description="None: the account's balance")


def create_app(
    core: CoreServices,
    auth: Auth,
    *,
    hosts: set[str],
    origins: set[str] | None = None,
    ui: Path | None = None,
) -> ASGIApp:
    api = FastAPI(title="Trading Companion local API", version="1", docs_url=None, redoc_url=None)
    allowed_origins = set(origins if origins is not None else APP_ORIGINS)
    allowed_origins |= {f"chrome-extension://{x}" for x in auth.paired()}
    approve_limit = RateLimiter(limit=10, window=60)
    kill_limit = RateLimiter(limit=3, window=60)
    pair_limit = RateLimiter(limit=5, window=60)

    def bearer(request: Request) -> str | None:
        h = request.headers.get("authorization", "")
        return h[7:] if h.lower().startswith("bearer ") else None

    def need(scope: S) -> Callable[[Request], Principal]:
        def dep(request: Request) -> Principal:
            p = auth.principal(bearer(request))
            if p is None:
                raise HTTPException(401, "Missing or invalid token")
            if scope not in p.scopes:
                raise HTTPException(403, f"This connection may not do that ({scope.value} needed)")
            request.state.principal = p.name
            return p

        return dep

    Read = Annotated[Principal, Depends(need(S.READ))]
    Approve = Annotated[Principal, Depends(need(S.APPROVE))]
    Simulate = Annotated[Principal, Depends(need(S.SIMULATE))]
    Stop = Annotated[Principal, Depends(need(S.STOP))]
    Trade = Annotated[Principal, Depends(need(S.TRADE))]
    Settings = Annotated[Principal, Depends(need(S.SETTINGS))]

    # -------------------------------------------------- errors and request log

    @api.exception_handler(HTTPException)
    async def http_error(_: Request, e: HTTPException) -> JSONResponse:
        codes = {401: "unauthorized", 403: "forbidden", 404: "not_found", 409: "conflict", 429: "rate_limited",
                 501: "not_available_yet", 503: "unavailable"}  # fmt: skip
        headers = {"WWW-Authenticate": "Bearer"} if e.status_code == 401 else None
        return JSONResponse(
            {"error": {"code": codes.get(e.status_code, "error"), "message": e.detail}},
            e.status_code,
            headers,
        )

    @api.exception_handler(RequestValidationError)
    async def bad_request(_: Request, e: RequestValidationError) -> JSONResponse:
        fields = [".".join(str(x) for x in err["loc"][1:]) + ": " + err["msg"] for err in e.errors()]
        return JSONResponse({"error": {"code": "invalid_request", "message": "; ".join(fields)[:500]}}, 422)

    @api.exception_handler(ConnectorError)
    async def platform_error(_: Request, e: ConnectorError) -> JSONResponse:
        code, status = ("rate_limited", 429) if isinstance(e, RateLimited) else ("unavailable", 503)
        return JSONResponse(
            {"error": {"code": code, "message": f"The trading platform did not answer: {e}"}}, status
        )

    @api.exception_handler(Exception)
    async def crash(_: Request, e: Exception) -> JSONResponse:
        log.error("internal error: %s", type(e).__name__)  # no message: it could hold data
        return JSONResponse(
            {"error": {"code": "internal", "message": "Something went wrong inside the app"}}, 500
        )

    @api.middleware("http")
    async def request_log(request: Request, call_next: Callable[[Request], Awaitable[Any]]) -> Any:
        response = await call_next(request)
        log.info("%s %s %s %s", request.method, request.url.path, response.status_code,
                 getattr(request.state, "principal", "-"))  # fmt: skip
        return response

    # -------------------------------------------------- read

    @api.get("/v1/health")
    async def health(_: Read) -> dict[str, Any]:
        e = core.engine
        return {"status": "ok", "paper_connected": e.paper.connected,
                "live_connected": bool(e.live and e.live.connected), "kill_switch": e.risk.ledger.state.kill_switch,
                "stop_file": e.stop_file(), "audit_chain_ok": core.audit.verify() is None,
                "mode": core.engine.permissions.effective(None).value}  # fmt: skip

    @api.get("/v1/accounts")
    async def accounts(_: Read) -> dict[str, Any]:
        out: dict[str, Any] = {"paper": (await core.engine.paper.account()).model_dump(mode="json")}
        if core.engine.live is not None:
            out["live"] = (await core.engine.live.account()).model_dump(mode="json")
        return out

    @api.get("/v1/symbols")
    async def symbols(_: Read, venue: str | None = None) -> list[dict[str, Any]]:
        return [
            s.model_dump(mode="json")
            for s in await core.connector(venue or core.default_venue()).list_symbols()
        ]

    @api.get("/v1/bars/{symbol}")
    async def bars(
        _: Read, symbol: str, timeframe: Timeframe = Timeframe.H1, count: int = 200, venue: str | None = None
    ) -> list[dict[str, Any]]:
        count = max(1, min(count, 5000))
        end = core.clock()
        start = end - timeframe.delta * count * 2 - timedelta(days=3)  # room for weekends and gaps
        got = await core.connector(venue or core.default_venue()).get_bars(symbol, timeframe, start, end)
        return [b.model_dump(mode="json") for b in got[-count:]]

    @api.get("/v1/positions")
    async def positions(_: Read, venue: str | None = None) -> list[dict[str, Any]]:
        if core.plans is not None:  # with live P&L, distance to stop and target
            return await core.plans.positions(None if venue is None else venue == "paper")
        return [
            p.model_dump(mode="json") for p in await core.connector(venue or core.default_venue()).positions()
        ]

    @api.get("/v1/strategies")
    async def strategies(_: Read) -> list[dict[str, Any]]:
        """The strategy library with each strategy's card, settings and validation status (T12)."""
        return catalog(core.engine.strategy_status)

    @api.get("/v1/strategies/templates")
    async def strategy_templates(_: Read) -> list[dict[str, Any]]:
        """Starting points for the Trading Plan builder."""
        return TEMPLATES

    @api.post("/v1/strategies/plans:check")
    async def check_plan(_: Read, plan: dict[str, Any]) -> dict[str, Any]:
        """Check a Trading Plan (entry / exit / management / risk). Plans always start on paper."""
        try:
            s = compile_plan(plan)
        except (ValueError, KeyError) as e:
            raise HTTPException(422, str(e)) from e
        return {"ok": True, "id": s.id, "status": "paper"}

    @api.get("/v1/analysis/{symbol}")
    async def analysis(_: Read, symbol: str, timeframe: Timeframe = Timeframe.H1) -> dict[str, Any]:
        """Chart reading, multi-timeframe context and strategy signals for one market (T10-T12)."""
        try:
            return await need_plans().analysis(symbol, timeframe)
        except PlanError as e:
            raise HTTPException(422, str(e)) from e

    @api.get("/v1/watchlist")
    async def watchlist(_: Read) -> list[dict[str, Any]]:
        return await need_plans().watch()

    @api.get("/v1/feed")
    async def feed(_: Read) -> dict[str, Any]:
        """How fresh the prices are: last tick time and age per market, ticks per minute, time per read."""
        return core.feed.snapshot(core.clock())

    @api.get("/v1/summary")
    async def summary(_: Read) -> dict[str, Any]:
        """Everything the mini bar shows."""
        return await need_plans().summary() | {
            "source": core.source,
            "setup_done": core.setup.state.done if core.setup is not None else True,
        }

    @api.post("/v1/positions/{position_id}:breakeven")
    async def breakeven(_: Trade, position_id: str, venue: str = "live") -> dict[str, Any]:
        conn = core.connector(venue)
        pos = next((p for p in await conn.positions() if p.id == position_id), None)
        if pos is None:
            raise HTTPException(
                404, "This trade is no longer open: its stop or target may have just been hit"
            )
        if pos.stop_loss == pos.open_price:
            raise HTTPException(409, "The stop is already at breakeven")
        ok = await core.engine.apply(
            Action("move_stop", pos.id, stop=pos.open_price, reason="breakeven (user)"),
            paper=venue == "paper",
        )
        if not ok:
            raise HTTPException(
                409, "The stop can only move closer to the price: breakeven is not tighter right now"
            )
        return {"position_id": pos.id, "stop": str(pos.open_price)}

    @api.post("/v1/positions/{position_id}:close")
    async def close_position(
        p: Trade, position_id: str, venue: str = "live", lots: Decimal | None = None
    ) -> dict[str, Any]:
        conn = core.connector(venue)
        pos = next((x for x in await conn.positions() if x.id == position_id), None)
        if pos is None:
            raise HTTPException(
                404, "This trade is no longer open: its stop or target may have just been hit"
            )
        partial = lots is not None and lots < pos.lots
        if lots is not None and lots <= 0:
            raise HTTPException(422, "Choose a size above zero")
        act = (Action("partial_close", position_id, lots=lots, reason=f"part closed by {p.name}") if partial
               else Action("close", position_id, reason=f"closed by {p.name}"))  # fmt: skip
        ok = await core.engine.apply(act, paper=venue == "paper")
        if not ok:
            raise HTTPException(
                409, "The platform refused to close it: try again, or close it in the platform itself"
            )
        return {
            "position_id": position_id,
            "closed": not partial,
            "lots": str(lots) if partial else str(pos.lots),
        }

    @api.post("/v1/positions/{position_id}:stop")
    async def move_stop(_: Trade, position_id: str, body: StopBody, venue: str = "live") -> dict[str, Any]:
        """T22: move the stop closer to the price (tighten only; the engine refuses a wider stop)."""
        conn = core.connector(venue)
        pos = next((x for x in await conn.positions() if x.id == position_id), None)
        if pos is None:
            raise HTTPException(
                404, "This trade is no longer open: its stop or target may have just been hit"
            )
        ok = await core.engine.apply(
            Action("move_stop", pos.id, stop=body.stop, reason="tightened (user)"), paper=venue == "paper"
        )
        if not ok:
            raise HTTPException(
                409, "The stop can only move closer to the price, and must stay on the losing side of it"
            )
        return {"position_id": pos.id, "stop": str(body.stop)}

    # -------------------------------------------------- full dashboard (T22)

    @api.get("/v1/home")
    async def home(_: Read) -> dict[str, Any]:
        return await dashboard.home(need_plans())

    @api.get("/v1/calendar")
    async def calendar(_: Read, hours: int = 48) -> list[dict[str, Any]]:
        return dashboard.calendar(need_plans(), hours)

    @api.get("/v1/markets/{symbol}")
    async def market_detail(_: Read, symbol: str) -> dict[str, Any]:
        try:
            return await dashboard.market_detail(need_plans(), symbol)
        except PlanError as e:
            raise HTTPException(422, str(e)) from e

    @api.get("/v1/chart/{symbol}")
    async def chart(
        _: Read,
        symbol: str,
        timeframe: Timeframe = Timeframe.H1,
        count: int = 300,
        until: AwareDatetime | None = None,
    ) -> dict[str, Any]:
        """The chart now, or as it stood at ``until`` (a past trade replayed from the journal)."""
        try:
            return await dashboard.chart(need_plans(), symbol, timeframe, count, until=until)
        except PlanError as e:
            raise HTTPException(422, str(e)) from e

    idea_caches: defaultdict[Timeframe, dashboard.IdeaCache] = defaultdict(dashboard.IdeaCache)

    @api.get("/v1/ideas")
    async def ideas(_: Read, timeframe: Timeframe = Timeframe.H1) -> dict[str, Any]:
        return await dashboard.ideas(need_plans(), idea_caches[timeframe], timeframe)

    @api.get("/v1/ideas/best")
    async def best_idea(_: Read) -> dict[str, Any]:
        """The least bad setup right now, with what speaks against it. Advice only: places nothing."""
        try:
            return await dashboard.best(need_plans(), idea_caches)
        except PlanError as e:
            raise HTTPException(409, str(e)) from e

    # -------------------------------------------------- news (T08 parts B–E)

    @api.get("/v1/news")
    async def news(_: Read, hours: int = 24, min_importance: int = 1) -> dict[str, Any]:
        """Tagged headlines about the watched markets, newest first, with the feed status. The direction hints
        are the typical reaction to such news, not a prediction."""
        plans = need_plans()
        mon = plans.news
        if mon is None:
            return {"headlines": [], "status": None, "calendar_warning": plans.calendar_warning()}
        return {"headlines": mon.recent(max(1, min(hours, 168)), min_importance), "status": mon.status(),
                "shocks": mon.store.shocks(plans.clock() - timedelta(hours=24)),
                "calendar_warning": plans.calendar_warning()}  # fmt: skip

    @api.get("/v1/news/settings")
    async def news_settings(_: Read) -> dict[str, Any]:
        plans = need_plans()
        s = plans.news.settings if plans.news is not None else NewsSettings()
        keys = {r.kind.value for r in core.vault.refs()}
        return {"settings": s.model_dump(), "keys": sorted(keys)}

    @api.put("/v1/news/settings")
    async def put_news_settings(p: Settings, body: NewsSettings) -> dict[str, Any]:
        mon = newsfeed.apply_settings(need_plans(), core.engine.data_dir, core.vault, body)
        core.audit.append(AuditType.SETTING_CHANGED, "news_settings", {"by": p.name} | body.model_dump())
        return {"settings": mon.settings.model_dump(), "status": mon.status()}

    @api.get("/v1/news/features/{symbol}")
    async def news_features(_: Read, symbol: str) -> dict[str, Any]:
        """Event features for strategies and the probability model (T27), as of now."""
        plans = need_plans()
        if plans.news is None:
            raise HTTPException(404, "News monitor is not running")
        return plans.news.features(symbol, plans.clock())

    @api.get("/v1/markets/{symbol}/events")
    async def market_events(_: Read, symbol: str, days: int = 7) -> list[dict[str, Any]]:
        """The next days' events that move this market, with the no-trade window each one creates."""
        return dashboard.upcoming(need_plans(), symbol, days)

    @api.put("/v1/journal/notes/{position_id}")
    async def note(_: Trade, position_id: str, body: NoteBody) -> dict[str, Any]:
        core.journal.set_note(position_id, body.text, core.clock())
        return {"position_id": position_id, "text": body.text.strip()}

    @api.get("/v1/orders")
    async def orders(_: Read, open_only: bool = False) -> list[dict[str, Any]]:
        os_ = core.engine.open_orders() if open_only else list(core.engine.orders.values())
        return [o.model_dump(mode="json") | {"client_order_id": o.client_order_id} for o in os_]

    @api.get("/v1/signals")
    async def signals(_: Read, days: int = 7) -> list[dict[str, Any]]:
        start = core.clock() - timedelta(days=max(1, min(days, 365)))
        return [s.model_dump(mode="json") for s in core.journal.signals(start)]

    @api.get("/v1/approvals")
    async def approvals(_: Read) -> list[dict[str, Any]]:
        return [o.model_dump(mode="json") | {"client_order_id": o.client_order_id}
                for o in core.engine.orders.values() if o.state is OrderState.AWAITING_APPROVAL]  # fmt: skip

    @api.get("/v1/journal")
    async def journal(_: Read, days: int = 7) -> dict[str, Any]:
        start = core.clock() - timedelta(days=max(1, min(days, 3650)))
        trades = core.journal.trades(start)
        notes = core.journal.notes()
        return {"trades": [t.model_dump(mode="json") | {"realised_r": None if t.realised_r is None else str(t.realised_r),
                                                        "note": notes.get(t.position_id) or t.note or None} for t in trades],
                "review": weekly_review(trades, core.journal.signals(start))}  # fmt: skip

    @api.post("/v1/journal/export")
    async def export_journal(_: Trade) -> dict[str, Any]:
        """Save every closed trade as a spreadsheet file (CSV, opens in Excel) in the data folder."""
        folder = (core.home or core.engine.data_dir) / "exports"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"trades-{core.clock():%Y-%m-%d-%H%M%S}.csv"
        return {"trades": core.journal.export_csv(path), "path": str(path)}

    # -------------------------------------------------- learn mode and coaching (T30)

    def learn_store() -> LearnStore:
        if core.learn is None:
            core.learn = LearnStore(core.engine.data_dir / "learn.db")
        return core.learn

    def refresh_suggestions(store: LearnStore) -> None:
        """Lessons the user's own trades point at (last 30 days) open early and are marked suggested."""
        now = core.clock()
        trades = core.journal.trades(now - timedelta(days=30))
        for f in coach_flags(trades, daily_limit=core.engine.risk.settings.max_trades_per_day):
            if f.lesson:
                store.suggest(f.lesson, f.text, now)
        for d in core.journal.debriefs(limit=10):
            if d.get("flags") and d.get("lesson_id"):
                store.suggest(d["lesson_id"], d.get("lesson_text", ""), now)

    @api.get("/v1/learn/glossary")
    async def learn_glossary(_: Read) -> dict[str, Any]:
        """One plain sentence per term for the panel's tap-to-explain popovers."""
        return {k: t.to_dict() for k, t in glossary().items()}

    @api.get("/v1/learn/lessons")
    async def learn_lessons(_: Read) -> list[dict[str, Any]]:
        store = learn_store()
        refresh_suggestions(store)
        return store.path()

    @api.get("/v1/learn/lessons/{lesson_id}")
    async def learn_lesson(_: Read, lesson_id: str) -> dict[str, Any]:
        ls = lesson(lesson_id)
        if ls is None:
            raise HTTPException(404, "No such lesson")
        if not learn_store().unlocked(lesson_id):
            raise HTTPException(409, "Finish the earlier lessons first")
        return ls.public()

    @api.post("/v1/learn/lessons/{lesson_id}/quiz")
    async def learn_quiz(_: Read, lesson_id: str, body: QuizBody) -> dict[str, Any]:
        ls = lesson(lesson_id)
        if ls is None:
            raise HTTPException(404, "No such lesson")
        store = learn_store()
        if not store.unlocked(lesson_id):
            raise HTTPException(409, "Finish the earlier lessons first")
        g = grade(ls, body.answers)
        store.record_quiz(lesson_id, g["score"], core.clock())
        return g

    @api.get("/v1/learn/challenges")
    async def learn_challenges(_: Read) -> list[dict[str, Any]]:
        return learn_store().challenges(core.journal.trades(core.clock() - timedelta(days=365)))

    @api.post("/v1/learn/challenges/{challenge_id}:start")
    async def learn_challenge_start(_: Read, challenge_id: str) -> list[dict[str, Any]]:
        try:
            learn_store().start(challenge_id, core.clock())
        except KeyError:
            raise HTTPException(404, "No such challenge") from None
        return learn_store().challenges(core.journal.trades(core.clock() - timedelta(days=365)))

    @api.get("/v1/learn/coach")
    async def learn_coach(_: Read, days: int = 7) -> dict[str, Any]:
        """Weekly coach report in plain language, with one focus for next week."""
        now = core.clock()
        d = max(1, min(days, 90))
        start = now - timedelta(days=d)
        return coach_report(core.journal.trades(start), core.journal.signals(start), now=now, days=d,
                            daily_limit=core.engine.risk.settings.max_trades_per_day)  # fmt: skip

    @api.get("/v1/journal/debriefs")
    async def debriefs(_: Read, limit: int = 10) -> list[dict[str, Any]]:
        """Debrief cards of the latest closed trades (paper and real), newest first."""
        return core.journal.debriefs(limit=max(1, min(limit, 100)))

    # -------------------------------------------------- approve (extension allowed)

    def limited(limiter: RateLimiter, key: str) -> None:
        if not limiter.allow(key):
            raise HTTPException(429, "Too many requests: wait a minute")

    @api.post("/v1/approvals/{coid}:approve")
    async def approve(p: Approve, coid: str, request: Request) -> dict[str, Any]:
        limited(approve_limit, p.name)
        if coid not in core.engine.orders:
            raise HTTPException(404, "No such order")
        try:
            o = await core.engine.approve(coid)
        except ValueError as e:
            raise HTTPException(409, str(e)) from None
        return {"client_order_id": coid, "state": o.state.value, "reasons": o.reasons}

    @api.post("/v1/approvals/{coid}:reject")
    async def reject(p: Approve, coid: str, body: ApprovalNote | None = None) -> dict[str, Any]:
        limited(approve_limit, p.name)
        o = core.engine.orders.get(coid)
        if o is None:
            raise HTTPException(404, "No such order")
        if o.state is not OrderState.AWAITING_APPROVAL:
            raise HTTPException(409, f"Order is {o.state.value}, not waiting for approval")
        core.engine.cancel(coid, (body.note if body and body.note else "rejected by the user"))
        return {"client_order_id": coid, "state": o.state.value}

    # -------------------------------------------------- trade

    @api.post("/v1/orders")
    async def submit(_: Trade, req: TradeRequest) -> dict[str, Any]:
        o = await core.engine.submit(req)
        return {
            "client_order_id": o.client_order_id,
            "state": o.state.value,
            "reasons": o.reasons,
            "warnings": o.warnings,
        }

    def need_plans() -> PlanService:
        if core.plans is None:
            raise HTTPException(503, "The planner is not connected yet")
        return core.plans

    @api.post("/v1/planner/run")
    async def plan(_: Simulate, req: TradePlanRequest) -> dict[str, Any]:
        try:
            return await need_plans().plan(req)
        except PlanError as e:
            raise HTTPException(409, str(e)) from None

    @api.post("/v1/planner/{plan_id}:send")
    async def send_plan(_: Trade, plan_id: str, body: SendPlan) -> dict[str, Any]:
        try:
            o = await need_plans().send(plan_id, paper=body.paper, confirmed=body.confirmed)
        except PlanError as e:
            raise HTTPException(409, str(e)) from None
        return {"client_order_id": o.client_order_id, "state": o.state.value, "paper": o.paper,
                "reasons": o.reasons, "warnings": o.warnings}  # fmt: skip

    @api.post("/v1/killswitch")
    async def kill(p: Stop, body: KillBody) -> dict[str, Any]:
        limited(kill_limit, p.name)
        reports = {}
        for venue, conn in (("live", core.engine.live), ("paper", core.engine.paper)):
            if conn is not None:
                r = await kill_switch(conn, core.engine.risk.ledger, close_positions=body.close_positions)
                reports[venue] = {
                    "closed": r.closed,
                    "cancelled": r.cancelled,
                    "failed": r.failed,
                    "to_do": r.to_do,
                }
        if core.golive is not None and "live" in reports:
            core.golive.kill_switch_used(reports["live"])
        if core.alerts is not None:
            core.alerts.event("kill_switch", {})
        core.audit.append(
            AuditType.KILL_SWITCH, "kill_switch", {"by": p.name, "close_positions": body.close_positions}
        )
        core.bus.publish("alert", {"event": "kill_switch", "by": p.name})
        return {"kill_switch": True, "venues": reports}

    @api.post("/v1/trading:resume")
    async def resume_trading(p: Settings, body: ResumeBody) -> dict[str, Any]:
        """Switch trading on again after the kill switch, or after a drawdown pause the user has reviewed.
        Daily and weekly loss limits are never lifted here: they end by themselves."""
        ledger = core.engine.risk.ledger
        for venue in ("paper", "live") if core.engine.live is not None else ("paper",):
            account_id = core.engine.account_id(venue == "paper")
            with ledger.book(account_id):
                halted, reason = ledger.state.halted, ledger.state.halt_reason
            if not halted:
                continue
            if not body.reviewed:
                raise HTTPException(409, f"Trading paused: {reason}. Look at your results in the "
                                         "Journal first, then confirm that you reviewed them.")  # fmt: skip
            acct = await core.connector(venue).account()
            with ledger.book(account_id):
                ledger.resume_after_review(acct.equity)
        ledger.set_kill_switch(False)
        if body.reviewed:
            core.engine.permissions.resume_auto()
        core.audit.append(
            AuditType.SETTING_CHANGED, "trading_resumed", {"by": p.name, "reviewed": body.reviewed}
        )
        core.bus.publish("alert", {"event": "trading_resumed"})
        return {"kill_switch": False, "halted": False}

    # -------------------------------------------------- settings, permissions, keys (app only)

    @api.get("/v1/settings")
    async def get_settings(_: Settings) -> dict[str, Any]:
        st = core.engine.risk.ledger.state
        return {"settings": st.settings.model_dump(mode="json"),
                "pending": {k: v.model_dump(mode="json") for k, v in st.pending.items()}}  # fmt: skip

    @api.put("/v1/settings")
    async def put_settings(p: Settings, body: SettingsBody) -> dict[str, Any]:
        old = core.engine.risk.ledger.state.settings.model_dump(mode="json")
        delayed = core.engine.risk.ledger.change_settings(body.settings, core.clock())
        new = body.settings.model_dump(mode="json")
        changes = {k: {"from": old[k], "to": new[k]} for k in new if old.get(k) != new[k]}
        core.audit.append(AuditType.SETTING_CHANGED, "risk_settings", {"by": p.name, "changes": changes,
                          "delayed": {k: v.isoformat() for k, v in delayed.items()}})  # fmt: skip
        return {
            "applied_now": [k for k in changes if k not in delayed],
            "waiting_24h": {k: v.isoformat() for k, v in delayed.items()},
        }

    @api.get("/v1/permissions")
    async def get_permissions(_: Settings) -> dict[str, Any]:
        pm = core.engine.permissions
        return {"state": pm.state.model_dump(mode="json"), "auto_unlocked": pm.auto_unlocked(core.clock()),
                "auto_lock_reason": pm.auto_lock_reason(core.clock()), "real_money": pm.real_money(),
                "confirm_again": pm.real_money() and pm.confirm_again()}  # fmt: skip

    @api.put("/v1/permissions")
    async def put_permissions(p: Settings, body: PermissionBody) -> dict[str, Any]:
        pm = core.engine.permissions
        live = core.engine.live
        real_money = bool(live is not None and getattr(live, "is_real", False))
        go_live = (
            real_money and body.level in (AutonomyLevel.APPROVE, AutonomyLevel.AUTO) and not body.strategy_id
        )
        if go_live:
            core.engine.risk.ledger.apply_due(core.clock())  # the text below names the limits in force
            if core.setup is not None and core.setup.state.live_locked:
                raise HTTPException(409, "Real-money trading stays locked until you confirm in Setup that this is "
                                         "money you could lose entirely without affecting rent, food or emergencies")  # fmt: skip
            phrase = (body.go_live_phrase or "").strip()
            left = core.setup.state.paper_days_left(core.clock()) if core.setup is not None else 0
            if left > 0 and phrase != BEGINNER_EARLY_PHRASE:
                raise HTTPException(409, f"Beginners practise on paper for {BEGINNER_PAPER_DAYS} days first "
                                         f"({left} day{'s' if left != 1 else ''} left). To trade real money "
                                         f'now anyway, type exactly: "{BEGINNER_EARLY_PHRASE}"')  # fmt: skip
            if phrase not in (GO_LIVE_PHRASE, BEGINNER_EARLY_PHRASE if left > 0 else GO_LIVE_PHRASE):
                st = core.engine.risk.ledger.state.settings
                acct = await live.account() if live is not None else None
                raise HTTPException(409, f"This lets the bot trade REAL money on {acct.account_id if acct else 'your account'}"
                                         f" (up to {st.risk_per_trade * 100:.2f}% per trade, stops for the day at "
                                         f"-{st.daily_loss_lock * 100:.1f}%). To confirm, type exactly: "
                                         f'"{GO_LIVE_PHRASE}"')  # fmt: skip
        try:
            if body.strategy_id:
                pm.set_strategy_mode(body.strategy_id, body.level)
            else:
                pm.set_account_mode(body.level, core.clock(), typed_phrase=body.typed_phrase)
        except AutoLockedError as e:
            raise HTTPException(409, str(e)) from None
        if go_live:
            core.engine.risk.ledger.confirm_raise()
        core.audit.append(AuditType.PERMISSION_CHANGED, "mode", {"by": p.name, "level": body.level.value,
                          "strategy": body.strategy_id, "override_phrase_used": bool(body.typed_phrase),
                          "real_money_confirmed": go_live})  # fmt: skip
        return {"effective": pm.effective(body.strategy_id).value}

    # -------------------------------------------------- first-run setup (T23)

    def setup_store() -> SetupStore:
        if core.setup is None:
            raise HTTPException(501, "Setup is not available in this mode")
        return core.setup

    @api.get("/v1/setup")
    async def get_setup(_: Settings) -> dict[str, Any]:
        from app.connectors.mt5.terminals import find_terminals

        st = setup_store().state
        terminals = await asyncio.to_thread(find_terminals)
        return {"onboarding": st.model_dump(mode="json"), "source": core.source,
                "platforms": describe_platforms(core.vault), "terminals": [{"name": t.name, "path": str(t.exe)} for t in terminals],
                "go_live_phrase": GO_LIVE_PHRASE, "default_risk": {k: str(v) for k, v in DEFAULT_RISK.items()},
                "skill": SKILL_LABEL.get(st.experience or "", None),
                "paper_days_left": st.paper_days_left(core.clock()), "beginner_early_phrase": BEGINNER_EARLY_PHRASE,
                "timeframe_for_checks": TIMEFRAME_FOR_CHECKS}  # fmt: skip

    @api.put("/v1/setup")
    async def put_setup(p: Settings, body: SetupBody) -> dict[str, Any]:
        store = setup_store()
        st = store.state
        before = st.model_dump(mode="json")
        changes = body.model_dump(exclude_none=True)
        if body.platform is not None and body.platform not in ("mt5", "demo", *PLATFORMS):
            raise HTTPException(422, "Unknown platform")
        if body.platform_settings is not None:
            chosen = PLATFORMS.get(body.platform or st.platform)
            # only known answers are kept: a key typed into the wrong box can never end up in this file
            changes["platform_settings"] = chosen.settings(body.platform_settings) if chosen else {}
        if body.trading_plan:
            try:
                compile_plan(body.trading_plan)
            except (ValueError, KeyError, TypeError, AttributeError) as e:
                raise HTTPException(422, str(e)) from e
        if body.experience and body.experience != st.experience and not st.done:
            # first run: the experience level sets the starting risk (smaller for beginners; applies at once).
            # T30: the skill level never raises a risk limit.
            cur = core.engine.risk.ledger.state.settings
            new_risk = min(cur.risk_per_trade, DEFAULT_RISK[body.experience])
            if new_risk < cur.risk_per_trade:
                target = cur.model_copy(update={"risk_per_trade": new_risk})
                core.engine.risk.ledger.change_settings(target, core.clock())
        for k, v in changes.items():
            setattr(st, k, v)
        if body.done and st.completed_at is None:
            st.completed_at = core.clock()
        if body.markets is not None and core.plans is not None:
            core.plans.watchlist = watchlist_for(list(st.markets))
        if body.trading_plan is not None and core.plans is not None:
            core.plans.user_plan = st.trading_plan
        store.save()
        after = st.model_dump(mode="json")
        core.audit.append(AuditType.SETTING_CHANGED, "onboarding", {"by": p.name,
                          "changes": {k: {"from": before[k], "to": after[k]} for k in changes if before[k] != after[k]}})  # fmt: skip
        where = ("platform", "mt5_terminal", "platform_settings")
        restart = any(before[k] != after[k] for k in where)
        if restart:  # another account: back to Paper until the user chooses otherwise
            core.engine.permissions.state.strategies.clear()
            core.engine.permissions.set_account_mode(AutonomyLevel.PAPER, core.clock())
        return {"onboarding": after, "restart_needed": restart}

    @api.post("/v1/setup/test")
    async def test_platform(_: Settings, body: PlatformTest) -> dict[str, Any]:
        """Connect to the chosen platform once, read what is there and disconnect. Places nothing."""
        if body.platform not in PLATFORMS:
            raise HTTPException(422, "Unknown platform")
        return await test_connection(
            body.platform, body.settings, core.vault, core.home or core.engine.data_dir
        )

    @api.get("/v1/setup/check")
    async def setup_check(_: Settings, capital: Decimal | None = None) -> dict[str, Any]:
        """Small-account explainer: can the smallest trade on each watched market stay inside the risk limit?"""
        if core.plans is None:
            raise HTTPException(501, "Not available in this mode")
        conn, _paper = core.plans.conn()
        acct = await conn.account()
        cap = capital if capital is not None and capital > 0 else acct.equity
        names = []
        for w in core.plans.watchlist:
            try:
                names.append(await core.plans.resolve(conn, w))
            except PlanError:
                continue
        specs = [s for s in await conn.list_symbols() if s.symbol in names]
        bars = await bars_for_check(conn, names, core.clock())
        risk = core.engine.risk.ledger.state.settings.risk_per_trade
        rows = small_account_check(specs, bars, cap, risk, acct.currency)
        return {"capital": str(cap), "currency": acct.currency, "risk_per_trade": str(risk), "markets": rows,
                "hint": cent_account_hint(cap, {s.asset_class for s in specs})}  # fmt: skip

    @api.post("/v1/setup/reset")
    async def reset_safe_defaults(p: Settings) -> dict[str, Any]:
        """'Reset to safe defaults': Paper mode now; default limits (stricter ones at once, looser after 24 h)."""
        pm = core.engine.permissions
        pm.state.strategies.clear()
        pm.set_account_mode(AutonomyLevel.PAPER, core.clock())
        delayed = core.engine.risk.ledger.change_settings(RiskSettings(), core.clock())
        core.audit.append(AuditType.SETTING_CHANGED, "reset_safe_defaults",
                          {"by": p.name, "delayed": {k: v.isoformat() for k, v in delayed.items()}})  # fmt: skip
        return {
            "mode": pm.effective(None).value,
            "waiting_24h": {k: v.isoformat() for k, v in delayed.items()},
        }

    @api.get("/v1/credentials")
    async def list_credentials(_: Settings) -> list[dict[str, Any]]:
        return [r.model_dump(mode="json") for r in core.vault.refs()]

    @api.post("/v1/credentials", status_code=201)
    async def add_credential(p: Settings, body: CredentialBody) -> dict[str, Any]:
        try:
            ref = core.vault.store(body.kind, body.label, body.value)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        core.audit.append(
            AuditType.SETTING_CHANGED,
            "credential_added",
            {"by": p.name, "id": ref.id, "kind": ref.kind.value},
        )
        if core.alerts is not None and ref.kind is CredentialKind.NOTIFY_URL:
            core.alerts.reload()
        return ref.model_dump(mode="json")  # id, kind, label and the last 4 characters only

    @api.delete("/v1/credentials/{ref_id}")
    async def delete_credential(p: Settings, ref_id: str) -> dict[str, Any]:
        if not core.vault.delete(ref_id):
            raise HTTPException(404, "No such credential")
        if core.alerts is not None:
            core.alerts.reload()
        core.audit.append(AuditType.SETTING_CHANGED, "credential_deleted", {"by": p.name, "id": ref_id})
        return {"deleted": ref_id}

    # -------------------------------------------------- system check, backup, restore (T25)

    def home_folder() -> Path:
        if core.home is None:
            raise HTTPException(501, "Not available in this mode")
        return core.home

    @api.get("/v1/system")
    async def get_system(_: Read) -> dict[str, Any]:
        return system.view(core)

    @api.get("/v1/system/update")
    async def newer_version(_: Settings) -> dict[str, Any]:
        """Asks GitHub whether a newer version is published. Downloads and installs nothing."""
        return await system.update_info()

    @api.post("/v1/system/check")
    async def run_system_check(_: Settings) -> dict[str, Any]:
        """The whole pipeline on a made-up market in a throw-away folder. Says nothing about making money."""
        return await system.check(core)

    @api.post("/v1/system/backup")
    async def make_backup(p: Settings) -> dict[str, Any]:
        """Journal, practice accounts and settings in one zip in the data folder. Never keys or passwords."""
        made = await system.save_backup(home_folder())
        core.audit.append(AuditType.SETTING_CHANGED, "backup_saved", {"by": p.name})
        return made

    @api.post("/v1/system/restore")
    async def restore_backup(p: Settings, body: RestoreBody) -> dict[str, Any]:
        """Checks the backup and keeps it for the next start, when it replaces the data here."""
        try:
            manifest = await system.park_restore(home_folder(), body.content)
        except BackupError as e:
            raise HTTPException(422, str(e)) from None
        core.audit.append(
            AuditType.SETTING_CHANGED, "restore_requested", {"by": p.name, "made_at": manifest.get("at")}
        )
        return {"made_at": manifest.get("at"), "restart_needed": True}

    golive_routes.add_routes(api, core, need)
    manual_routes.add_routes(api, core, need)

    # -------------------------------------------------- browser-extension pairing

    @api.get("/v1/pairing")
    async def pairing(_: Settings) -> dict[str, Any]:
        return {"extension_id": EXTENSION_ID, "paired": auth.paired()}

    @api.post("/v1/pairing/start")
    async def pairing_start(p: Settings, body: PairStart) -> dict[str, str]:
        code = auth.start_pairing(body.extension_id)
        core.audit.append(
            AuditType.PERMISSION_CHANGED, "pairing_started", {"by": p.name, "extension": body.extension_id}
        )
        return {"code": code}

    @api.post("/v1/pairing/complete")
    async def pairing_complete(body: PairComplete, request: Request) -> dict[str, str]:
        limited(pair_limit, "pairing")
        token = auth.complete_pairing(body.extension_id, body.code)
        if token is None:
            raise HTTPException(403, "Wrong or expired code: start pairing again in the app")
        allowed_origins.add(f"chrome-extension://{body.extension_id}")
        core.audit.append(AuditType.PERMISSION_CHANGED, "extension_paired", {"extension": body.extension_id})
        return {"token": token, "scopes": " ".join(sorted(s.value for s in EXTENSION_SCOPES))}

    @api.delete("/v1/pairing/{extension_id}")
    async def unpair(p: Settings, extension_id: str) -> dict[str, Any]:
        n = auth.revoke(f"extension:{extension_id}")
        allowed_origins.discard(f"chrome-extension://{extension_id}")
        core.audit.append(
            AuditType.PERMISSION_CHANGED, "extension_unpaired", {"by": p.name, "extension": extension_id}
        )
        return {"revoked": n}

    @api.post("/v1/backtests")
    async def run_backtest(_: Read, body: BacktestBody) -> dict[str, Any]:
        """Backtest a library strategy on this account's history with honest costs and your risk rules (T13).
        Read-only: nothing is traded. Takes seconds on daily bars, longer on fast timeframes."""
        try:
            return await need_plans().backtest(
                body.strategy, body.symbols, body.timeframe, body.years, body.balance
            )
        except PlanError as e:
            raise HTTPException(422, str(e)) from e

    @api.get("/v1/backtests")
    async def list_backtests(_: Read) -> list[dict[str, Any]]:
        """Saved backtest summaries, newest first."""
        return need_plans().backtests()

    @api.post("/v1/validations")
    async def run_validation(_: Read, body: ValidationBody) -> dict[str, Any]:
        """The validation lab (T14): walk-forward, kept-back test, costs x2, random entries, Deflated Sharpe,
        overfitting, robustness, related markets, paper results. Returns the report card and records the
        approval. Read-only: nothing is traded. Takes a minute or two on daily bars."""
        try:
            return await need_plans().validate(body.strategy, body.symbols, body.timeframe, body.years)
        except PlanError as e:
            raise HTTPException(422, str(e)) from e

    @api.post("/v1/goals")
    async def goal_plan(_: Read, body: GoalBody) -> dict[str, Any]:
        """T15: how likely a goal is with these strategies, the realistic range of outcomes, and the risk per
        trade that best serves the objective within the loss limit. Uses the validation lab's out-of-sample trades
        only. Read-only."""
        try:
            goal = UserGoal(**body.model_dump())
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        try:
            return await need_plans().goal(goal)
        except PlanError as e:
            raise HTTPException(422, str(e)) from e

    @api.post("/v1/models/train")
    async def train_model(_: Read, body: TrainBody) -> dict[str, Any]:
        """T27: fit the meta-label model for one strategy, pooled across these markets and timeframes, and judge
        it out of sample. Read-only. The model is used only if it beats the plain win rate."""
        try:
            return await need_plans().train_model(body.strategy, body.symbols, body.timeframes, body.years)
        except PlanError as e:
            raise HTTPException(422, str(e)) from e

    @api.get("/v1/models")
    async def list_models(_: Read) -> list[dict[str, Any]]:
        """Saved probability models: out-of-sample report and live reliability."""
        return need_plans().models_view()

    @api.get("/v1/validations")
    async def list_validations(_: Read) -> list[dict[str, Any]]:
        """Every strategy approval record (status, numbers, when it must be re-validated), newest first."""
        return need_plans().approvals()

    # -------------------------------------------------- copy trading: analysis only (T18)

    @api.get("/v1/copy/traders")
    async def list_traders(_: Read) -> list[dict[str, Any]]:
        """Traders you have checked, newest first: verdict, score and the main reason."""
        return [brief(c) for c in need_plans().traders().cards()]

    @api.get("/v1/copy/traders/{trader_id}")
    async def trader_card(_: Read, trader_id: str) -> dict[str, Any]:
        """The full card: reasons, requirements, danger checks, numbers, chart and the most you could allocate."""
        card = need_plans().traders().card(trader_id)
        if card is None:
            raise HTTPException(404, "No such trader")
        return card

    @api.post("/v1/copy/traders:import", status_code=201)
    async def import_trader(_: Settings, body: TraderFileBody) -> dict[str, Any]:
        """Check a trader from a file they shared: MT4 or MT5 HTML report, Myfxbook or another closed-trades CSV.
        Read-only: nothing is copied."""
        try:
            data = base64.b64decode(body.content, validate=True)
        except ValueError as e:
            raise HTTPException(422, "The file did not arrive complete. Try again.") from e
        try:
            return await need_plans().add_trader(body.name, data=data, start_balance=body.start_balance,
                                                 screened=body.screened)  # fmt: skip
        except PlanError as e:
            raise HTTPException(422, str(e)) from e

    @api.post("/v1/copy/traders:from-account", status_code=201)
    async def trader_from_account(_: Settings, body: TraderBody) -> dict[str, Any]:
        """Check the account open in MetaTrader 5. To check another trader, log MetaTrader in with the investor
        (read-only) password they gave you; the app never sees it."""
        try:
            return await need_plans().add_trader(
                body.name, start_balance=body.start_balance, screened=body.screened
            )
        except PlanError as e:
            raise HTTPException(422, str(e)) from e

    @api.delete("/v1/copy/traders/{trader_id}")
    async def remove_trader(_: Settings, trader_id: str) -> dict[str, bool]:
        """Forget a trader: deletes the saved history and card from this computer."""
        if not need_plans().traders().remove(trader_id):
            raise HTTPException(404, "No such trader")
        return {"removed": True}

    # -------------------------------------------------- copier: paper account only (T19)

    def shown(c: Copy) -> dict[str, Any]:
        return copy_view(c, need_plans().copier().trouble.get(c.id, "") if c.status != "stopped" else "")

    @api.get("/v1/copy/copies")
    async def list_copies(_: Read) -> list[dict[str, Any]]:
        """Traders being followed in the paper account: results, differences from the trader, and what was skipped."""
        copies = need_plans().copier().copies.values()
        return [shown(c) for c in sorted(copies, key=lambda c: c.started, reverse=True)]

    @api.post("/v1/copy/copies", status_code=201)
    async def start_copy(_: Trade, body: CopyBody) -> dict[str, Any]:
        """Follow the trader whose account is open in MetaTrader 5, with paper money. The trader is checked again
        first; Avoid is refused."""
        try:
            return shown(await need_plans().start_copy(body.name, body.settings, screened=body.screened,
                                                       accept_unproven=body.accept_unproven))  # fmt: skip
        except PlanError as e:
            raise HTTPException(422, str(e)) from e

    @api.post("/v1/copy/copies/{copy_id}:pause")
    async def pause_copy(_: Trade, copy_id: str) -> dict[str, Any]:
        """No new trades; copies that are open are still managed."""
        try:
            return shown(await need_plans().copier().pause(copy_id))
        except CopyError as e:
            raise HTTPException(409, str(e)) from e

    @api.post("/v1/copy/copies/{copy_id}:resume")
    async def resume_copy(_: Trade, copy_id: str) -> dict[str, Any]:
        try:
            return shown(await need_plans().copier().resume(copy_id))
        except CopyError as e:
            raise HTTPException(409, str(e)) from e

    @api.post("/v1/copy/copies/{copy_id}:stop")
    async def stop_copy(_: Trade, copy_id: str, body: StopCopyBody) -> dict[str, Any]:
        try:
            return shown(await need_plans().copier().stop(copy_id, close=body.close))
        except CopyError as e:
            raise HTTPException(409, str(e)) from e

    @api.delete("/v1/copy/copies/{copy_id}")
    async def remove_copy(_: Trade, copy_id: str) -> dict[str, bool]:
        """Forget a stopped copy and its log."""
        try:
            await need_plans().copier().remove(copy_id)
        except CopyError as e:
            raise HTTPException(409, str(e)) from e
        return {"removed": True}

    # -------------------------------------------------- live stream

    @api.websocket("/v1/stream")
    async def stream(ws: WebSocket) -> None:
        await ws.accept()
        try:  # token in the first message, never in the URL (URLs end up in logs)
            first = await asyncio.wait_for(ws.receive_json(), 5)
        except WebSocketDisconnect:  # the page was closed before it said anything
            return
        except (TimeoutError, ValueError, KeyError):
            await ws.close(4401)
            return
        p = auth.principal(first.get("token") if isinstance(first, dict) else None)
        if p is None or S.READ not in p.scopes:
            await ws.close(4401)
            return
        q = core.bus.subscribe()
        try:
            await ws.send_json({"kind": "hello", "data": {"as": p.name}})
            while True:
                msg = await q.get()
                await ws.send_json(json.loads(json.dumps(msg, default=_jsonable)))
        except WebSocketDisconnect:
            pass
        finally:
            core.bus.unsubscribe(q)

    if ui is not None:  # server mode (T25): the panel's own files; they hold no data and need no token
        from fastapi.staticfiles import StaticFiles

        api.mount("/", StaticFiles(directory=ui, html=True))
    return Guard(api, hosts=hosts, origins=allowed_origins, pairing=auth.pairing_with)


def _jsonable(o: Any) -> Any:
    if isinstance(o, Decimal | datetime):
        return str(o) if isinstance(o, Decimal) else o.isoformat()
    return str(o)


# ---------------------------------------------------------------- start-up


PORTS = range(47811, 47816)  # where the browser extension looks for the app


def free_port() -> int:
    """One of the app's own ports, or any free one when all five are taken (the extension then cannot find it)."""
    for port in PORTS:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s, contextlib.suppress(OSError):
            s.bind((LOOPBACK, port))
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((LOOPBACK, 0))
        return int(s.getsockname()[1])


async def serve(
    core: CoreServices,
    *,
    port: int | None = None,
    origins: set[str] | None = None,
    extra: list[Callable[[], Coroutine[Any, Any, None]]] | None = None,
    token: str | None = None,
    ui: Path | None = None,
) -> None:
    """Start on 127.0.0.1 and hand the port and a fresh token to the desktop shell as one JSON line on stdout.

    ``extra``: more background loops (price mirroring, demo ticks) that run as long as the server.
    ``token`` and ``ui``: server mode (T25), where the link must survive a restart and there is no window."""
    import uvicorn

    port = port or free_port()
    auth = Auth(store=core.home / "pairings.json" if core.home is not None else None)
    if token is None:
        shown = auth.issue_app_token()
    else:
        auth.accept_app_token(token)
        shown = "see headless.token in the data folder"  # stdout of a server often ends up in a log file
    app = create_app(core, auth, hosts={f"{LOOPBACK}:{port}", f"localhost:{port}"}, origins=origins, ui=ui)
    config = uvicorn.Config(
        app, host=LOOPBACK, port=port, access_log=False, log_level="warning", lifespan="off"
    )
    sys.stdout.write(json.dumps({"event": "ready", "port": port, "token": shown}) + "\n")
    sys.stdout.flush()
    background = [asyncio.create_task(core.engine.run())]
    background += [asyncio.create_task(job()) for job in extra or []]
    if core.plans is not None and core.plans.overlay is not None:
        overlay = core.plans.overlay

        async def flush_overlay() -> None:
            while True:
                overlay.flush()
                await asyncio.sleep(1)

        background.append(asyncio.create_task(flush_overlay()))
    if core.plans is not None:
        plans = core.plans

        async def watch_approvals() -> (
            None
        ):  # T14: live results outside the backtest's range -> back to paper
            while True:
                with contextlib.suppress(Exception):
                    for key, reason in plans.monitor_approvals():
                        if core.alerts is not None:
                            core.alerts.event("strategy_paused", {"strategy": key, "reason": reason})
                await asyncio.sleep(300)

        async def replay_ideas() -> None:  # T20: what skipped ideas would have done
            while True:
                await asyncio.sleep(3600)
                with contextlib.suppress(Exception):
                    await plans.replay_skipped()

        background.append(asyncio.create_task(watch_approvals()))
        background.append(asyncio.create_task(replay_ideas()))
        background.append(asyncio.create_task(plans.copier().run()))
    try:
        await uvicorn.Server(config).serve()
    finally:
        for t in background:
            t.cancel()
