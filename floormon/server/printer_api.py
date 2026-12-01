"""What the printers on the user's floors report.

    GET /api/v1/printers[?device=ID][&again=1]

Signed-in IT users on this machine.  Reading only: the addresses come from the
floor plans, never from the request.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.printers.status import Printers
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok
from floormon.server.monitor_api import IT_ROLES

log = logging.getLogger(__name__)


def create_router(*, printers: Printers, verifier: Any) -> APIRouter:
    router = APIRouter(prefix="/api/v1")

    @router.get("/printers")
    async def listed(request: Request, device: str = "", again: int = 0) -> JSONResponse:
        if not _is_direct_local_browser(request):
            return _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return _err("forbidden", "IT sign-in required", 403)
        try:
            rows = await asyncio.to_thread(printers.listed, again=bool(again),
                                           device_id=device[:64])
        except Exception as exc:  # noqa: BLE001 - e.g. the database is unreachable
            log.warning("printers: cannot read: %s", type(exc).__name__)
            return _err("store_error", "the data store cannot be read", 500)
        return _ok({"printers": rows})

    return router
