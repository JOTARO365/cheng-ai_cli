"""The "Backup / Cert" page.

    GET  /api/v1/watch
    POST /api/v1/watch {kind, name, ...}          add            (owner or IT administrator)
    POST /api/v1/watch/{id}/remove                               (owner or IT administrator)
    POST /api/v1/watch/{id}/restored              a restore was tested today (IT)
    POST /api/v1/watch/check [{id}]               look now (IT)

Signed-in IT users on this machine; writes also need an allowed Origin.  Only
approvers add entries, because an entry makes this computer connect somewhere.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES
from floormon.watch.book import WatchBook, notice_of
from floormon.watch.checks import WatchError
from floormon.work import notices, rules

log = logging.getLogger(__name__)


def create_router(*, book: WatchBook, verifier: Any,
                  allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/watch")
    busy = asyncio.Lock()

    def _refuse(request: Request, *, write: bool, manage: bool = False):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if manage and session.get("role") not in rules.APPROVER_ROLES:
            return None, _err("not_an_approver", "an administrator does this", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _do(work: Any, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(work, *args), None
        except WatchError as exc:
            return None, _err(exc.code, f"watch: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("watch: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the list cannot be used", 500)

    async def _listed(session: dict, **extra: Any) -> JSONResponse:
        found, bad = await _do(book.listed)
        if bad is not None:
            return bad
        return _ok({**found, **extra,
                    "can_edit": session.get("role") in rules.APPROVER_ROLES})

    def _tell(request: Request, worse: list[dict]) -> None:
        for found in worse:
            notices.send(request.app.state, *notice_of(found))

    @router.get("")
    async def look(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        return refused or await _listed(session)

    @router.post("")
    async def add(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True, manage=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        number, bad = await _do(book.add, body)
        if bad is not None:
            return bad
        await audit.record(request, session, "watch_add", str(number), kind=body.get("kind"))
        worse, bad = await _do(book.check, number)       # say at once how it is
        if bad is not None:
            return bad
        _tell(request, worse)
        return await _listed(session, added=number)

    @router.post("/check")
    async def check(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        if busy.locked():
            return _err("busy", "a check is already running", 429)
        async with busy:
            worse, bad = await _do(book.check)
        if bad is not None:
            return bad
        _tell(request, worse)
        return await _listed(session, new=len(worse))

    @router.post("/{number}/remove")
    async def remove(number: int, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True, manage=True)
        if refused:
            return refused
        name, bad = await _do(book.remove, number)
        if bad is not None:
            return bad
        await audit.record(request, session, "watch_remove", str(number), item=name)
        return await _listed(session)

    @router.post("/{number}/restored")
    async def restored(number: int, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        name, bad = await _do(book.restored, number)
        if bad is not None:
            return bad
        await audit.record(request, session, "restore_tested", str(number), item=name)
        worse, bad = await _do(book.check, number)
        if bad is not None:
            return bad
        _tell(request, worse)
        return await _listed(session)

    return router
