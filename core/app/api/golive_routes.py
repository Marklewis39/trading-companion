# no `from __future__ import annotations`: FastAPI must resolve the scope aliases at runtime
"""Endpoints of T26: the go-live checklist, the test on a demo account, phone alerts and the strategies that run."""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.autopilot import Autopilot, JobError
from app.broker_test import BrokerTestError
from app.broker_test import run as test_broker
from app.domain import Timeframe
from app.golive import GoLive, daily_lock_works
from app.golive import attach as lock_auto
from app.journal import AuditType

from .alerts import AlertError, PhoneAlerts
from .auth import Scope as S
from .glue import PlanError

if TYPE_CHECKING:
    from .server import CoreServices


class BrokerTestBody(BaseModel):
    symbol: str = Field(min_length=1, max_length=30)


class CodeBody(BaseModel):
    code: str = Field(min_length=4, max_length=10)


class QuietBody(BaseModel):
    quiet_start: str | None = Field(
        default=None, max_length=5, description="Local time such as 22:00; null = none"
    )
    quiet_end: str | None = Field(default=None, max_length=5)
    tz: str = Field(default="UTC", max_length=60, description="Time zone name, e.g. Africa/Nairobi")


class JobBody(BaseModel):
    strategy: str = Field(max_length=60)
    symbol: str = Field(min_length=1, max_length=30)
    timeframe: Timeframe


class DemoBody(BaseModel):
    on: bool


def attach(core: "CoreServices", data_dir: Path, shared: Path | None = None) -> None:
    """Plug the checklist, phone alerts and the strategy runner into the core."""
    home = shared or data_dir
    core.alerts = PhoneAlerts(core.vault, home / "alerts.json", core.clock)
    if core.plans is None:
        return
    plans = core.plans
    core.golive = GoLive(core.engine, plans.lab, home / "golive.json", str(core.source.get("account", "")), core.clock,
                         phone=lambda: core.alerts is not None and core.alerts.confirmed)  # fmt: skip
    lock_auto(core.engine, core.golive)
    core.engine.fast_trading_ok = lambda: (
        core.setup is not None
        and core.setup.state.fast_trading_ok(core.engine.permissions.state.paper_started, core.clock())
    )
    core.engine.demo_strategies = lambda: core.setup is not None and core.setup.state.demo_strategies
    core.autopilot = Autopilot(plans, data_dir / "autopilot.json")


def add_routes(api: FastAPI, core: "CoreServices", need: Callable[[S], Any]) -> None:
    testing = asyncio.Lock()

    def golive() -> GoLive:
        if core.golive is None:
            raise HTTPException(501, "Not available in this mode")
        return core.golive

    def alerts() -> PhoneAlerts:
        if core.alerts is None:
            raise HTTPException(501, "Not available in this mode")
        return core.alerts

    def pilot() -> Autopilot:
        if core.autopilot is None:
            raise HTTPException(501, "Not available in this mode")
        return core.autopilot

    read, settings, trade = Depends(need(S.READ)), Depends(need(S.SETTINGS)), Depends(need(S.TRADE))

    @api.get("/v1/golive", dependencies=[read])
    async def checklist() -> dict[str, Any]:
        return golive().view()

    @api.post("/v1/golive/limits")
    async def review_limits(p: Any = settings) -> dict[str, Any]:
        """The user read their limits. The daily stop is tried out with them on a made-up account first."""
        g = golive()
        conn = core.connector("paper")
        specs = await conn.list_symbols()
        spec = next((s for s in specs if s.quote == "USD"), specs[0])
        quote = await conn.quote(spec.symbol)
        if not daily_lock_works(core.engine.risk.settings, spec, quote):
            raise HTTPException(409, "The daily loss limit did not stop a trade in the test. Do not trade real money; "
                                     "run the system check in Settings.")  # fmt: skip
        g.limits_reviewed()
        core.audit.append(AuditType.SETTING_CHANGED, "limits_reviewed", {"by": p.name})
        return g.view()

    @api.post("/v1/golive/test-broker")
    async def run_broker_test(body: BrokerTestBody, p: Any = trade) -> dict[str, Any]:
        """Places and closes the smallest orders on a DEMO account. Refused on any other account."""
        live = core.engine.live
        if live is None:
            raise HTTPException(409, "No trading platform is connected.")
        if testing.locked():
            raise HTTPException(409, "The test is already running.")
        async with testing:
            try:
                if core.plans is None:
                    raise HTTPException(501, "Not available in this mode")
                symbol = await core.plans.resolve(live, body.symbol)
                steps = await test_broker(live, symbol)
            except PlanError as e:
                raise HTTPException(409, str(e)) from None
            except BrokerTestError as e:
                core.audit.append(
                    AuditType.SETTING_CHANGED, "broker_test", {"by": p.name, "ok": False, "why": str(e)}
                )
                raise HTTPException(409, str(e)) from None
        golive().demo_test_passed()
        core.audit.append(AuditType.SETTING_CHANGED, "broker_test", {"by": p.name, "ok": True})
        return {"steps": steps} | golive().view()

    # ------------------------------------------------------------ phone alerts

    @api.get("/v1/alerts", dependencies=[settings])
    async def get_alerts() -> dict[str, Any]:
        return alerts().view()

    @api.put("/v1/alerts", dependencies=[settings])
    async def put_alerts(body: QuietBody) -> dict[str, Any]:
        try:
            alerts().set_quiet(body.quiet_start, body.quiet_end, body.tz)
        except AlertError as e:
            raise HTTPException(422, str(e)) from None
        return alerts().view()

    @api.post("/v1/alerts/test", dependencies=[settings])
    async def send_code() -> dict[str, Any]:
        try:
            await alerts().send_code()
        except AlertError as e:
            raise HTTPException(409, str(e)) from None
        return {"sent": True}

    @api.post("/v1/alerts/confirm", dependencies=[settings])
    async def confirm_code(body: CodeBody) -> dict[str, Any]:
        try:
            ok = alerts().confirm(body.code)
        except AlertError as e:
            raise HTTPException(409, str(e)) from None
        if not ok:
            raise HTTPException(409, "That is not the code we sent. Look at the newest message.")
        return alerts().view()

    # ------------------------------------------------------------ strategies that run by themselves

    @api.get("/v1/autopilot", dependencies=[read])
    async def running() -> dict[str, Any]:
        return pilot().view()

    @api.post("/v1/autopilot", status_code=201)
    async def add_job(body: JobBody, p: Any = settings) -> dict[str, Any]:
        """Run a strategy on one market. The permission mode decides what happens with its signals."""
        try:
            job = await pilot().add(body.strategy, body.symbol, body.timeframe)
        except (JobError, PlanError) as e:
            raise HTTPException(409, str(e)) from None
        core.audit.append(AuditType.SETTING_CHANGED, "autopilot_added", {"by": p.name, "job": job.key})
        return pilot().view()

    @api.post("/v1/autopilot:demo")
    async def demo_strategies(body: DemoBody, p: Any = settings) -> dict[str, Any]:
        """Let strategies that are not approved yet trade the connected DEMO account. Real money is never touched."""
        view = pilot().view
        if core.setup is None:
            raise HTTPException(501, "Not available in this mode")
        if body.on and not view()["demo"]["available"]:
            raise HTTPException(409, "No demo account is connected. This works on a demo account only.")
        core.setup.state.demo_strategies = body.on
        core.setup.save()
        core.audit.append(AuditType.SETTING_CHANGED, "demo_strategies", {"by": p.name, "on": body.on})
        return view()

    @api.post("/v1/autopilot:remove")
    async def remove_job(body: JobBody, p: Any = settings) -> dict[str, Any]:
        key = f"{body.strategy}|{body.symbol}|{body.timeframe.value}"
        if not pilot().remove(key):
            raise HTTPException(404, "That strategy is not running")
        core.audit.append(AuditType.SETTING_CHANGED, "autopilot_removed", {"by": p.name, "job": key})
        return pilot().view()
