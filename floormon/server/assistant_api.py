"""The AI assistant page: IT staff ask the active provider.

    GET  /api/v1/assistant        which provider answers, and whether it can
    POST /api/v1/assistant/ask    {messages, include_status}

Signed-in IT roles on this machine; POST also needs an allowed Origin.  Which
provider is used is the administrator's setting (/api/v1/ai/*).  The audit log
records who asked, which provider and whether the status was attached, never
the text.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.ai import assistant, service
from floormon.ratelimit import Limited, Limiter
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES, active_incidents, device_rows

log = logging.getLogger(__name__)


def create_router(
    *,
    store: Any,
    floor_data: dict,
    user_floors: Any,
    verifier: Any,
    allowed_origins: frozenset[str],
    printers: Any = None,
    addresses: Any = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/assistant")
    limiter = assistant.Limiter()

    def _refuse(request: Request, *, write: bool) -> tuple[dict | None, JSONResponse | None]:
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    def _status_text() -> str:
        rows = device_rows(floor_data, user_floors, store)
        if printers is not None:              # what the printers themselves report
            rows = printers.annotate(rows)
        if addresses is not None:             # shared, changed or moved addresses
            rows = addresses.annotate(rows)
        return assistant.snapshot(rows, list(active_incidents(store)), datetime.now(timezone.utc))

    rate = Limiter({"user": (20, 60), "ip": (40, 60), "dept": (60, 60)})

    @router.get("")
    async def state(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused
        return _ok(await asyncio.to_thread(service.active_state, str(session.get("role"))))

    @router.post("/ask")
    async def ask(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        attach = body.get("include_status") is True
        user = str(session.get("user_id"))
        try:
            rate.check(user=user, ip=request.client.host if request.client else "", dept=str(session.get("dept") or ""))
        except Limited as exc:                                          # SEC-6: before anything reaches the model
            return _err("rate_limited", f"too many questions ({exc.scope}); wait {exc.retry_after}s", 429)
        try:
            messages = assistant.check_messages(body.get("messages"))
            limiter.start(user)
        except service.AIError as exc:
            return _err(exc.code, f"assistant: {exc.code}", exc.status)
        try:
            try:
                status = await asyncio.to_thread(_status_text) if attach else None
            except Exception as exc:  # noqa: BLE001 - e.g. the database is unreachable
                log.warning("assistant: cannot read the status: %s", type(exc).__name__)
                return _err("store_error", "the data store cannot be read", 500)
            try:
                answer = await asyncio.to_thread(
                    service.converse, str(session.get("role")), messages,
                    assistant.system_prompt(status),
                    "assistant_chat_with_status" if attach else "assistant_chat")
            except service.AIError as exc:
                await audit.record(request, session, "assistant_ask", result=exc.code,
                                   status_attached=attach)
                return _err(exc.code, f"assistant: {exc.code}", exc.status)
        finally:
            limiter.finish(user)
        await audit.record(request, session, "assistant_ask", answer["provider"],
                           model=answer["model"], status_attached=attach, result="ok")
        return _ok({**answer, "status_attached": attach})

    return router
