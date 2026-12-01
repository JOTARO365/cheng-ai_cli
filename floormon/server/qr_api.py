"""QR codes to print: they open a work order or a device on the field page.

    GET /api/v1/qr                          whether a code would work, and why not
    GET /api/v1/qr/order/{wo_id}.svg
    GET /api/v1/qr/device/{device_id}.svg

Signed-in IT users on this machine.  A code holds only the address of the field
page and which thing to show: no sign-in, no key.  Whoever scans it still signs
in.  It stops working if the server's address changes.
"""
from __future__ import annotations

import io
import re
from typing import Any

import segno
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok
from floormon.server.monitor_api import IT_ROLES

_DEVICE = re.compile(r"[a-z0-9][a-z0-9-]{0,30}")


def svg(text: str) -> bytes:
    out = io.BytesIO()
    segno.make(text, error="m", micro=False).save(
        out, kind="svg", scale=6, border=4, dark="#000000", light="#ffffff")
    return out.getvalue()


def create_router(*, work: Any, verifier: Any) -> APIRouter:
    router = APIRouter(prefix="/api/v1/qr")

    def _refuse(request: Request) -> JSONResponse | None:
        if not _is_direct_local_browser(request):
            return _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return _err("forbidden", "IT sign-in required", 403)
        return None

    def _page(request: Request) -> tuple[str, str]:
        """(the field page's address, "") or ("", why a code would not work)."""
        door = getattr(request.app.state, "lan", None)
        state = door.state() if door is not None else None
        if not state or not state["running"]:
            return "", "door_shut"
        if not state["parts"].get("tech"):
            return "", "part_off"
        return state["url"].rstrip("/") + "/tech", ""

    def _code(request: Request, fragment: str) -> Response:
        page, why = _page(request)
        if why:
            return _err(why, f"qr: {why}", 409)
        return Response(svg(f"{page}#{fragment}"), media_type="image/svg+xml",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @router.get("")
    async def state(request: Request) -> JSONResponse:
        refused = _refuse(request)
        if refused:
            return refused
        page, why = _page(request)
        return _ok({"available": not why, "reason": why, "page": page})

    @router.get("/order/{wo_id}.svg")
    async def order(wo_id: int, request: Request) -> Response:
        refused = _refuse(request)
        if refused:
            return refused
        if not 0 < wo_id < 10**9:
            return _err("not_found", "no such work order", 404)
        return _code(request, f"wo={wo_id}")

    @router.get("/device/{device_id}.svg")
    async def device(device_id: str, request: Request) -> Response:
        refused = _refuse(request)
        if refused:
            return refused
        if not _DEVICE.fullmatch(device_id) or work.device(device_id) is None:
            return _err("not_found", "no such device", 404)
        return _code(request, f"d={device_id}")

    return router
