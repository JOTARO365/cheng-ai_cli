"""Device addresses: what answers where, and IT's decision on a change.

    GET  /api/v1/addresses
    POST /api/v1/addresses/check              ask every device's address now
    POST /api/v1/addresses/find               look for devices that moved (scans the local network)
    POST /api/v1/addresses/{device_id}/accept {mac}     the new hardware is the right one

Signed-in IT users on this machine; writes also need an allowed Origin, and only
the owner, or an IT account the owner granted the MAC right, accepts new hardware (without the device table there are no grants: owner or IT administrator).  Addresses come from the
floor plans, never from the request.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.devices.addresses import AddressBook, AddressError, notice_of
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES
from floormon.work import notices, rules

log = logging.getLogger(__name__)


def create_router(*, book: AddressBook, verifier: Any,
                  allowed_origins: frozenset[str],
                  granted: Any = None) -> APIRouter:
    router = APIRouter(prefix="/api/v1/addresses")
    busy = asyncio.Lock()                  # one look at the network at a time

    async def _may_decide(session: dict) -> bool:
        if granted is None:
            return session.get("role") in rules.APPROVER_ROLES
        if session.get("role") == "owner":
            return True
        try:
            return session.get("user_id") in await asyncio.to_thread(granted)
        except Exception as exc:  # noqa: BLE001 - unreadable grants: only the owner
            log.warning("addresses: grants unreadable: %s", type(exc).__name__)
            return False

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _do(work: Any, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(work, *args), None
        except AddressError as exc:
            return None, _err(exc.code, f"addresses: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001 - e.g. the database is unreachable
            log.warning("addresses: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    async def _shown(session: dict, listed: dict) -> dict:
        return {**listed, "can_accept": await _may_decide(session)}

    @router.get("")
    async def look(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused
        found, bad = await _do(book.listed)
        return bad if bad is not None else _ok(await _shown(session, found))

    async def _look_at_network(request: Request, work: Any) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        if busy.locked():
            return _err("busy", "a check is already running", 429)
        async with busy:
            new, bad = await _do(work)
            if bad is not None:
                return bad
            for finding in new:
                notices.send(request.app.state, *notice_of(finding))
            found, bad = await _do(book.listed)
        return bad if bad is not None else _ok({**await _shown(session, found), "new": len(new)})

    @router.post("/check")
    async def check(request: Request) -> JSONResponse:
        return await _look_at_network(request, book.check)

    @router.post("/find")
    async def find(request: Request) -> JSONResponse:
        return await _look_at_network(request, book.find_moved)

    @router.post("/{device_id}/accept")
    async def accept(device_id: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        if not await _may_decide(session):
            return _err("not_an_approver", "the owner, or an account the owner granted, does this", 403)
        body, bad = await _read_object(request)
        if bad:
            return bad
        _, bad = await _do(book.accept, str(session.get("user_id")), device_id[:64],
                           body.get("mac"))
        if bad is not None:
            return bad
        await audit.record(request, session, "address_accept", device_id[:64],
                           mac=str(body.get("mac"))[:17])
        found, bad = await _do(book.listed)
        return bad if bad is not None else _ok(await _shown(session, found))

    return router
