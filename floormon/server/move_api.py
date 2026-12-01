"""Announced moves of equipment.

    GET  /api/v1/moves
    POST /api/v1/moves                  {device_id, to_room, to_dept, hours}
    POST /api/v1/moves/{id}             {action: arrived|confirm|cancel}

Signed-in IT users on this machine; announcing and closing a move are for the
owner or an IT administrator.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.accounts.service import DEPARTMENTS
from floormon.devices.moves import MoveBook, MoveError
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES
from floormon.work import rules

log = logging.getLogger(__name__)


def create_router(*, book: MoveBook, verifier: Any, allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/moves")

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write:
            if not is_origin_allowed(request.headers.get("origin"), allowed_origins):
                return None, _err("forbidden", "Origin not allowed for write routes", 403)
            if session.get("role") not in rules.APPROVER_ROLES:
                return None, _err("not_an_approver", "an administrator does this", 403)
        return session, None

    async def _do(call: Any, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(call, *args), None
        except MoveError as exc:
            return None, _err(exc.code, f"moves: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("moves: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    async def _shown(session: dict) -> JSONResponse:
        found, bad = await _do(book.listed)
        if bad is not None:
            return bad
        return _ok({**found, "departments": list(DEPARTMENTS),
                    "can_manage": session.get("role") in rules.APPROVER_ROLES})

    @router.get("")
    async def look(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        return refused or await _shown(session)

    @router.post("")
    async def declare(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        number, bad = await _do(book.declare, str(session.get("user_id")), body.get("device_id"),
                                body.get("to_room"), body.get("to_dept"), body.get("hours"))
        if bad is not None:
            return bad
        await audit.record(request, session, "move_declare", str(number),
                           device=body.get("device_id"), room=body.get("to_room"))
        return await _shown(session)

    @router.post("/{number}")
    async def act(number: int, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        move, bad = await _do(book.act, str(session.get("user_id")), number, body.get("action"))
        if bad is not None:
            return bad
        await audit.record(request, session, "move_close", str(number), result=move["state"],
                           device=move["device_id"])
        return await _shown(session)

    return router
