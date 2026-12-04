"""The ransomware look (floormon/watch/ransom.py): what it watches, switching it, looking now.

    GET  /api/v1/ransom            {on, folders, last_look, thresholds}      IT and owner
    POST /api/v1/ransom/settings   {on, folders: [{label, path}]}            administrator or owner
    POST /api/v1/ransom/scan       look now                                  administrator or owner

Signed-in users on this machine; writes need an allowed Origin.  It only reads the folders.
"""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.watch import ransom
from floormon.watch.ransom import RansomError, RansomWatch

log = logging.getLogger(__name__)
SEE = ("it_staff", "it_admin", "owner")
CHANGE = ("it_admin", "owner")


def create_router(*, watch: RansomWatch, verifier: object, allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/ransom")

    def _refuse(request: Request, roles: tuple[str, ...], *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in roles:
            return None, _err("forbidden", "sign-in with the right role required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _do(call, *args):
        try:
            return await asyncio.to_thread(call, *args), None
        except RansomError as exc:
            return None, _err(exc.code, f"ransom: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("ransom: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the look failed", 500)

    @router.get("")
    async def look(request: Request) -> JSONResponse:
        _, refused = _refuse(request, SEE, write=False)
        if refused:
            return refused
        found, bad = await _do(watch.settings)
        return bad if bad is not None else _ok({**found, "thresholds": ransom.NEED, "every_sec": ransom.SCAN_SEC})

    @router.post("/settings")
    async def change(request: Request) -> JSONResponse:
        session, refused = _refuse(request, CHANGE, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        done, bad = await _do(watch.change, body.get("on"), body.get("folders"))
        if bad is not None:
            return bad
        await audit.record(request, session, "ransom_settings", "folders", on=done["on"], folders=len(done["folders"]))
        return _ok(done)

    @router.post("/scan")
    async def scan(request: Request) -> JSONResponse:
        session, refused = _refuse(request, CHANGE, write=True)
        if refused:
            return refused
        made, bad = await _do(watch.look)
        if bad is not None:
            return bad
        await audit.record(request, session, "ransom_scan", "now", opened=len(made))
        return _ok({"opened": made, **watch.settings()})

    return router
