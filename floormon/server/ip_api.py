"""The "IP overview" page.

    GET  /api/v1/ip                    the last scan beside the floor plans
    POST /api/v1/ip/scan               look at the local network now
    POST /api/v1/ip/mode {mac, mode}   what a person says: "static", "dhcp" or "" (not known)

Signed-in IT users on this machine; writes also need an allowed Origin.  The network
scanned is this computer's own, never one taken from the request.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.devices.ip_overview import IpOverview, ScanError
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES

log = logging.getLogger(__name__)


def create_router(*, overview: IpOverview, verifier: Any, allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/ip")
    busy = asyncio.Lock()

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _view() -> JSONResponse:
        try:
            return _ok(await asyncio.to_thread(overview.view))
        except Exception as exc:  # noqa: BLE001 - e.g. the database is unreachable
            log.warning("ip overview failed: %s", type(exc).__name__)
            return _err("store_error", "the data store cannot be used", 500)

    @router.get("")
    async def look(request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        return refused if refused else await _view()

    @router.post("/scan")
    async def scan(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        if busy.locked():
            return _err("busy", "a scan is already running", 429)
        async with busy:
            try:
                done = await asyncio.to_thread(overview.scan)
            except ScanError as exc:
                return _err("scan_unavailable", str(exc), 503)
            except Exception as exc:  # noqa: BLE001 - system call failures must not leak details
                log.warning("ip scan failed: %s", type(exc).__name__)
                return _err("scan_failed", "the network scan failed", 502)
        if done:
            await audit.record(request, session, "lan_scan", done[0], found=done[1])
        return await _view()

    @router.post("/mode")
    async def mode(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        mac, value = body.get("mac"), body.get("mode")
        if not isinstance(mac, str) or not isinstance(value, str) or not await asyncio.to_thread(overview.set_mode, mac[:17], value):
            return _err("bad_request", "a MAC address and static, dhcp or nothing", 400)
        await audit.record(request, session, "ip_mode", mac[:17], mode=value)
        return await _view()

    return router
