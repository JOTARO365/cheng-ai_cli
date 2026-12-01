"""The "Server" page: opening the staff door and choosing what staff may use.

    GET  /api/v1/server/lan
    POST /api/v1/server/lan {enabled, address, port, parts}
    GET  /api/v1/server/lan/certificate        the authority's certificate, to install

Signed-in IT users on this machine.  Only the owner or an IT administrator
changes anything, and opening the door (or moving it) needs a sign-in within the
last 15 minutes.  The staff door itself cannot reach these routes.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from floormon.lan.control import LanError
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES
from floormon.server.work_api import _fresh
from floormon.work import rules

log = logging.getLogger(__name__)


def create_router(*, verifier: Any, allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/server/lan")

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write:
            if session.get("role") not in rules.APPROVER_ROLES:
                return None, _err("not_an_approver", "an administrator does this", 403)
            if not is_origin_allowed(request.headers.get("origin"), allowed_origins):
                return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    def _shown(request: Request, session: dict, state: dict) -> dict:
        return {**state, "available": True,
                "can_change": session.get("role") in rules.APPROVER_ROLES}

    @router.get("")
    async def look(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused
        controller = getattr(request.app.state, "lan", None)
        if controller is None:
            return _ok({"available": False})
        return _ok(_shown(request, session, controller.state()))

    @router.post("")
    async def change(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        controller = getattr(request.app.state, "lan", None)
        if controller is None:
            return _err("not_available", "needs sign-in with passwords", 409)
        enabled, address, port = body.get("enabled"), body.get("address"), body.get("port")
        if (enabled is True and controller.needs_opening(True, address, port)
                and not _fresh(session)):
            return _err("sign_in_again", "sign in again to open the door", 403)
        try:
            state = await controller.apply(enabled, address, port, body.get("parts"))
        except LanError as exc:
            await audit.record(request, session, "lan_settings", "staff-door", result=exc.code)
            return _err(exc.code, f"server: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("lan settings failed: %s", type(exc).__name__)
            return _err("store_error", "the change failed", 500)
        await audit.record(
            request, session, "lan_settings", "staff-door", result="ok",
            enabled=state["running"], address=state["address"], port=state["port"],
            parts=",".join(sorted(k for k, on in state["parts"].items() if on)))
        return _ok(_shown(request, session, state))

    @router.get("/certificate")
    async def certificate(request: Request) -> Response:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        controller = getattr(request.app.state, "lan", None)
        path = controller.certificate() if controller else None
        if path is None:
            return _err("not_found", "no certificate yet", 404)
        return FileResponse(path, media_type="application/x-x509-ca-cert",
                            filename="vissanic-ca.crt")

    return router
