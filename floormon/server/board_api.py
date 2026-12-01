"""Announcements on the staff page, written by IT.

    GET  /api/v1/board
    POST /api/v1/board                {text, level: problem|info, hours}
    POST /api/v1/board/{id}/end

Signed-in IT users on this machine; writes need an allowed Origin.  Staff read
them through the LAN page only (floormon.lan.app).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.lan.board import Board, BoardError
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES

log = logging.getLogger(__name__)


def create_router(*, board: Board, verifier: Any, allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/board")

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
        except BoardError as exc:
            return None, _err(exc.code, f"board: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("board: failed: %s", type(exc).__name__)
            return None, _err("store_error", "that did not work", 500)

    def _shown(request: Request) -> JSONResponse:
        door = getattr(request.app.state, "lan", None)
        state = door.state() if door is not None else None
        return _ok({"news": board.listed(),
                    # whether staff can actually see it now
                    "door_open": bool(state and state["running"]),
                    "part_on": bool(state and state["parts"].get("news"))})

    @router.get("")
    async def look(request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        return refused or _shown(request)

    @router.post("")
    async def post(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        number, bad = await _do(board.post, str(session.get("user_id")), body.get("text"),
                                body.get("level"), body.get("hours"))
        if bad is not None:
            return bad
        await audit.record(request, session, "board_post", str(number), level=body.get("level"),
                           hours=body.get("hours"))
        return _shown(request)

    @router.post("/{number}/end")
    async def end(number: int, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        _, bad = await _do(board.end, number)
        if bad is not None:
            return bad
        await audit.record(request, session, "board_end", str(number))
        return _shown(request)

    return router
