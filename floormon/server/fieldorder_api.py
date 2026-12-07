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
from fastapi.responses import JSONResponse

from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _ok, _read_object
from floormon.workorder import WorkOrderError, from_guide, generate
from floormon.workorder.service import IT_ROLES, WorkOrders

STATUS = {"not_found": 404, "not_yours": 403, "expert_only": 403}


def create_router(*, orders: WorkOrders, floor: Callable[[], dict], guide: Callable[[int], dict | None], verifier: Any,
                  allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/fieldorders")

    def _who(request: Request, *, write: bool):
        session = verifier.verify(request)
        if session is None or not session.get("user_id"):
            return None, _err("unauthorized", "sign in", 401)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    def _fail(err: WorkOrderError) -> JSONResponse:
        return _err(err.code, f"workorder: {err.code}", STATUS.get(err.code, 400))

    @router.get("")
    async def mine(request: Request) -> JSONResponse:
        session, refused = _who(request, write=False)
        if refused:
            return refused
        return _ok({"orders": orders.mine(str(session["user_id"]), str(session.get("role")))})

    @router.get("/{wo_id}")
    async def one(wo_id: str, request: Request) -> JSONResponse:
        session, refused = _who(request, write=False)
        if refused:
            return refused
        try:
            return _ok(orders.view(wo_id, str(session["user_id"]), str(session.get("role"))))
        except WorkOrderError as err:
            return _fail(err)

    @router.post("")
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

    @router.post("/{wo_id}/sync")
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
        return _ok(out)

    return router
