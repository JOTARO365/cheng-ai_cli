"""Field work orders over HTTP (T-25/T-26; docs/WORKORDER.md).  Not the IT work orders of work_api: these are the documents a person takes on site.

    GET  /api/v1/fieldorders              the orders of the signed-in person (IT sees all)
    GET  /api/v1/fieldorders/{id}
    POST /api/v1/fieldorders              IT: {device_id, guide_id, assignee, title?, detail?, priority?}  makes one from a reviewed or draft guide
    POST /api/v1/fieldorders/{id}/sync    {ops, base_rev?, base_status?}  what was done on site, possibly offline

A signed-in user; writes need an allowed Origin.  The status held here is the truth: an older status from a phone is refused and reported."""
from __future__ import annotations

import asyncio
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _ok, _read_object
from floormon.workorder import WorkOrderError, from_guide, generate
from floormon.workorder import qr
from floormon.workorder.service import IT_ROLES, WorkOrders

STATUS = {"not_found": 404, "not_yours": 403, "expert_only": 403}


def create_router(*, orders: WorkOrders, floor: Callable[[], dict], guide: Callable[[int], dict | None], verifier: Any,
                  allowed_origins: frozenset[str], history: Callable[[str], dict] = lambda device_id: {"cases": [], "feedback": [], "guides": []}) -> APIRouter:
    router = APIRouter()
    router_fo = APIRouter(prefix="/api/v1/fieldorders")

    def _who(request: Request, *, write: bool):
        session = verifier.verify(request)
        if session is None or not session.get("user_id"):
            return None, _err("unauthorized", "sign in", 401)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    def _fail(err: WorkOrderError) -> JSONResponse:
        return _err(err.code, f"workorder: {err.code}", STATUS.get(err.code, 400))

    @router_fo.get("")
    async def mine(request: Request) -> JSONResponse:
        session, refused = _who(request, write=False)
        if refused:
            return refused
        return _ok({"orders": orders.mine(str(session["user_id"]), str(session.get("role")))})

    @router_fo.get("/{wo_id}")
    async def one(wo_id: str, request: Request) -> JSONResponse:
        session, refused = _who(request, write=False)
        if refused:
            return refused
        try:
            return _ok(orders.view(wo_id, str(session["user_id"]), str(session.get("role"))))
        except WorkOrderError as err:
            return _fail(err)

    @router_fo.post("")
    async def make(request: Request) -> JSONResponse:
        session, refused = _who(request, write=True)
        if refused:
            return refused
        if session.get("role") not in IT_ROLES:
            return _err("forbidden", "IT only", 403)
        body, bad = await _read_object(request)
        if bad:
            return bad
        number = body.get("guide_id")
        row = guide(number) if type(number) is int else None
        assignee = body.get("assignee")
        if row is None or not isinstance(assignee, str) or not assignee:
            return _err("bad_request", "guide_id and assignee are needed", 400)
        case = {"id": str(body.get("case_id", ""))[:64], "title": body.get("title", ""), "detail": body.get("detail", ""),
                "priority": body.get("priority", "normal"), "device_id": body.get("device_id")}
        try:
            wo = generate(case, floor(), playbook=from_guide(row))
            made = await asyncio.to_thread(orders.add, wo, assignee)
        except WorkOrderError as err:
            return _fail(err)
        await audit.record(request, session, "fieldorder_made", wo["wo_id"])
        return _ok(made, status=201)

    @router_fo.post("/{wo_id}/sync")
    async def sync(wo_id: str, request: Request) -> JSONResponse:
        session, refused = _who(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        try:
            out = await asyncio.to_thread(orders.sync, wo_id, str(session["user_id"]), str(session.get("role")), body.get("ops"), body.get("base_rev"), body.get("base_status"))
        except WorkOrderError as err:
            return _fail(err)
        await audit.record(request, session, "fieldorder_sync", wo_id, applied=out["applied"], refused=len(out["refused"]))
        newly = out.pop("confirmed_now", [])
        if newly:                                                      # who unlocked risky steps is the question an audit will ask
            await audit.record(request, session, "fieldorder_locked_confirmed", wo_id, count=len(newly), steps=newly)
        return _ok(out)

    def _device(device_id: str) -> dict | None:
        return next((d for d in floor().get("devices", []) if d.get("id") == device_id), None)

    def _it(request: Request):
        session, refused = _who(request, write=False)
        if refused:
            return None, refused
        if session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT only", 403)
        return session, None

    @router.get("/d/{device_id}")
    async def scanned(device_id: str) -> Response:
        """What a QR code opens.  It shows nothing itself: it sends the browser to the viewer, which asks for a sign-in."""
        try:
            qr.device_path(device_id)
        except qr.QrError:
            return Response(status_code=404)
        return RedirectResponse(f"/viewer/app.html#d={device_id}", status_code=302)

    @router.get("/api/v1/devices/{device_id}/page")
    async def device_page(device_id: str, request: Request) -> JSONResponse:
        session, refused = _it(request)
        if refused:
            return refused
        dev = _device(device_id)
        if dev is None:
            return _err("not_found", "no such device", 404)
        mine = [{"wo_id": o["wo"]["wo_id"], "summary": o["wo"].get("summary", ""), "status": o["wo"]["status"]}
                for o in orders.mine(str(session["user_id"]), str(session.get("role"))) if device_id in o["wo"]["location"]["device_ids"]]
        return _ok({"device": {"id": device_id, "room": str(dev.get("room", "")), "critical": bool(dev.get("critical")), "zone": str(dev.get("zone", ""))},
                    "orders": mine, **history(device_id)})

    @router.get("/api/v1/devices/{device_id}/qr.svg")
    async def device_qr(device_id: str, request: Request, base: str = "") -> Response:
        _, refused = _it(request)
        if refused:
            return refused
        if _device(device_id) is None:
            return _err("not_found", "no such device", 404)
        chosen = (base or str(request.base_url)).rstrip("/")
        if chosen not in allowed_origins:
            return _err("bad_base", "the address must be one this server is allowed to use", 400)
        try:
            return Response(qr.svg(qr.device_url(chosen, device_id)), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})
        except qr.QrError as err:
            return _err(err.args[0], "bad address", 400)

    router.include_router(router_fo)
    return router
