"""What the owner and the administrators can see of the hardening switches (T-64).

    GET /api/v1/hardening/status    {switches: {ai, remediation}, owners: {...}, recovery_code: bool}

Read only.  The switches themselves are pulled outside the web page (an environment variable or a file
on the server, floormon/hardening/switches.py) so that nobody has to sign in to stop the system.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.hardening import recovery, switches
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok

log = logging.getLogger(__name__)
ROLES = ("it_admin", "owner")


def create_router(*, accounts: Any, verifier: Any, codes: "recovery.RecoveryCode | None" = None) -> APIRouter:
    router = APIRouter(prefix="/api/v1/hardening")
    code_file = codes or recovery.RecoveryCode()

    @router.get("/status")
    async def status(request: Request) -> JSONResponse:
        if not _is_direct_local_browser(request):
            return _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in ROLES:
            return _err("forbidden", "administrator sign-in required", 403)
        try:
            owners = await asyncio.to_thread(recovery.owners, accounts)
        except Exception as exc:  # noqa: BLE001
            log.warning("hardening: failed: %s", type(exc).__name__)
            return _err("store_error", "the data store cannot be used", 500)
        return _ok({"switches": switches.state(), "owners": owners, "recovery_code": code_file.exists()})

    return router
