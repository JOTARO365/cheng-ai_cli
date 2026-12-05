"""The system's own health and the diagnostics bundle.

    GET /api/v1/health               {at, overall, checks[]}                IT roles
    GET /api/v1/health/diagnostics   a zip with no secrets (see health/diagnostics.py)   administrator or owner

Signed-in users on this machine.  The bundle download is recorded in the audit log.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok

log = logging.getLogger(__name__)
SEE = ("it_staff", "it_admin", "owner")
BUNDLE = ("it_admin", "owner")


def create_router(*, look: Callable[[], dict], bundle: Callable[[dict], bytes], verifier: Any) -> APIRouter:
    router = APIRouter(prefix="/api/v1/health")

    def _session(request: Request, roles: tuple[str, ...]):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        who = verifier.verify(request)
        if who is None or who.get("role") not in roles:
            return None, _err("forbidden", "sign-in with the right role required", 403)
        return who, None

    @router.get("")
    async def health(request: Request) -> JSONResponse:
        who, refused = _session(request, SEE)
        if refused:
            return refused
        try:
            report = await asyncio.to_thread(look)
            return _ok({**report, "me": {"sub": who.get("user_id"), "role": who.get("role")}})
        except Exception as exc:  # noqa: BLE001
            log.warning("health: failed: %s", type(exc).__name__)
            return _err("store_error", "the look failed", 500)

    @router.get("/diagnostics")
    async def diagnostics(request: Request) -> Response:
        who, refused = _session(request, BUNDLE)
        if refused:
            return refused
        try:
            report = await asyncio.to_thread(look)
            data = await asyncio.to_thread(bundle, report)
        except Exception as exc:  # noqa: BLE001
            log.warning("health: bundle failed: %s", type(exc).__name__)
            return _err("store_error", "the bundle could not be made", 500)
        await audit.record(request, who, "diagnostics_bundle", "download", bytes=len(data))
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
        return Response(content=data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="vissanix-diagnostics-{stamp}.zip"',
                                 "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    return router
