"""The summary and trends page.

    GET  /api/v1/insight?days=7|30|90
    POST /api/v1/insight/settings     {digest_on, hour, risk_on?}  (owner or IT administrator)
    GET  /api/v1/insight/figures?days=                          what the AI would be given
    POST /api/v1/insight/explain      {days}                    send those figures to the AI

Signed-in IT users on this machine; writes need an allowed Origin.  A personal
subscription answers its owner only (floormon.ai.service).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.ai import assistant, service as ai
from floormon.insight.service import Insight
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES
from floormon.work import rules
from floormon.work.rules import WorkError

log = logging.getLogger(__name__)


def create_router(*, insight: Insight, verifier: Any, allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/insight")
    limiter = assistant.Limiter()

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _do(call: Any, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(call, *args), None
        except (WorkError, ai.AIError) as exc:
            return None, _err(exc.code, f"insight: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("insight: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    async def _shown(session: dict, days: int) -> JSONResponse:
        found, bad = await _do(insight.view, days)
        if bad is not None:
            return bad
        return _ok({**found, "settings": insight.settings(),
                    "provider": ai.active_state(str(session.get("role"))),
                    "can_change": session.get("role") in rules.APPROVER_ROLES})

    @router.get("")
    async def look(request: Request, days: int = 30) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        return refused or await _shown(session, days)

    @router.post("/settings")
    async def change(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        if session.get("role") not in rules.APPROVER_ROLES:
            return _err("not_an_approver", "an administrator does this", 403)
        body, bad = await _read_object(request)
        if bad:
            return bad
        done, bad = await _do(insight.change, body.get("digest_on"), body.get("hour"), body.get("risk_on"))
        if bad is not None:
            return bad
        await audit.record(request, session, "digest_settings", "daily",
                           on=done["digest_on"], hour=done["hour"], risk=done["risk_on"])
        return _ok({"settings": done})

    @router.get("/figures")
    async def figures(request: Request, days: int = 30) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        text, bad = await _do(insight.figures, days)
        return bad if bad is not None else _ok({"figures": text})

    @router.post("/explain")
    async def explain(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        days = body.get("days")
        if type(days) is not int:
            return _err("bad_request", "which period", 400)
        user = str(session.get("user_id"))
        try:
            limiter.start(user)
        except ai.AIError as exc:
            return _err(exc.code, f"insight: {exc.code}", exc.status)
        try:
            done, bad = await _do(insight.explain, str(session.get("role")), days, ai)
        finally:
            limiter.finish(user)
        if bad is not None:
            return bad
        await audit.record(request, session, "insight_explain", str(days),
                           provider=done["provider"], model=done["model"])
        return _ok(done, status=201)

    return router
