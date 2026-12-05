"""Device location over HTTP (docs/LOCATION.md).

    GET  /api/v1/locations                       found-and-unlocated devices, places waiting for confirmation, confirmed places, recent scans
    POST /api/v1/locations/{device_id}/declare   {room, hours}   an IT administrator announces a move
    POST /api/v1/locations/{device_id}/confirm   {room?}         an IT administrator confirms (or chooses) the room

IT users on this machine; the two writes are for an IT administrator only and need an allowed Origin.  This records and reminds; it changes
no network.  The page for the person at the wall socket is on the staff door (/loc/<socket>), not here."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.devices.location import LocationBook, LocationError
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES

log = logging.getLogger(__name__)


def create_router(*, book: LocationBook, verifier: Any, allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/locations")

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _do(call: Any, *args: Any, **kwargs: Any):
        try:
            return await asyncio.to_thread(lambda: call(*args, **kwargs)), None
        except LocationError as exc:
            return None, _err(exc.code, f"location: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("location: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the location book cannot be used", 500)

    @router.get("")
    async def board(request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        return _ok(book.board())

    @router.post("/{device_id}/declare")
    async def declare(device_id: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        done, failed = await _do(book.declare, device_id, body.get("room"), by=str(session.get("user_id")), role=str(session.get("role")),
                                 hours=body.get("hours", 24))
        if failed:
            return failed
        await audit.record(request, session, "location_declare", device_id, room=str(body.get("room"))[:60])
        return _ok(done)

    @router.post("/{device_id}/confirm")
    async def confirm(device_id: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        room = body.get("room", "")
        done, failed = await _do(book.confirm, device_id, by=str(session.get("user_id")), role=str(session.get("role")),
                                 room=room if isinstance(room, str) else "")
        if failed:
            return failed
        await audit.record(request, session, "location_confirm", device_id)
        return _ok(done)

    return router
