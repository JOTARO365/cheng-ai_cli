"""Change management over HTTP (docs/CHANGE.md).

    GET  /api/v1/changes                  the calendar (newest by planned start) and the numbers   IT roles, owner
    GET  /api/v1/changes/{id}             one change with its plan hash, approvals and events
    POST /api/v1/changes                  create a draft (IT staff)
    POST /api/v1/changes/{id}/edit|submit|cancel|start|rolled-back|close      the requester or an administrator
    POST /api/v1/changes/{id}/approve     {seen_hash}   the hash of the plan the approver was shown
    POST /api/v1/changes/{id}/reject      {reason}
    POST /api/v1/changes/{id}/complete    {results:[{ok:true|false}...], note}
    POST /api/v1/changes/{id}/review      {note}

Signed-in users on this machine; writes need an allowed Origin.  An R2 approval needs the approver to have
signed in or typed the password again within the last five minutes.  The risk level is computed from the plan, never taken from the request.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.change.rules import ChangeError
from floormon.change.service import REQUESTERS, Changes
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.stepup import StepUp

log = logging.getLogger(__name__)
SEE = ("it_staff", "it_admin", "owner")


def create_router(*, changes: Changes, verifier: Any, allowed_origins: frozenset[str], step_up: StepUp | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/v1/changes")

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in SEE:
            return None, _err("forbidden", "IT or owner sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _do(call: Any, *args: Any, **kwargs: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(lambda: call(*args, **kwargs)), None
        except ChangeError as exc:
            return None, _err(exc.code.split(":")[0], f"change: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("changes: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    def _who(session: dict) -> dict:
        return {"by": str(session.get("user_id")), "role": str(session.get("role"))}

    step = step_up or StepUp()

    def _signed_in_at(session: dict) -> datetime | None:
        return step.at(session)

    @router.get("")
    async def board(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused
        ready, bad = await _do(changes.ready)
        if bad is not None or not ready:
            return _ok({"ready": False, "changes": []})
        _, bad = await _do(changes.sweep)                   # expire what was never started, flag what overran
        if bad is not None:
            return bad
        rows, bad = await _do(changes.board)
        if bad is not None:
            return bad
        stats, bad = await _do(changes.statistics)
        if bad is not None:
            return bad
        return _ok({"ready": True, "me": {"sub": session.get("user_id"), "role": session.get("role")}, "can_ask": session.get("role") in REQUESTERS,
                    "changes": rows, "statistics": stats})

    @router.get("/{change_id}")
    async def one(change_id: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused
        doc, bad = await _do(changes.get, change_id)
        if bad is not None:
            return bad
        own, bad = await _do(changes.may_approve_own_edit, doc, **_who(session))        # so the screen offers the button
        return bad if bad is not None else _ok({**doc, "may_approve_own_edit": own})

    @router.post("")
    async def create(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        doc, bad = await _do(changes.create, fields=body, **_who(session))
        if bad is not None:
            return bad
        await audit.record(request, session, "change_created", doc["change_id"], risk=doc["risk"])
        return _ok(doc, status=201)

    def _simple(name: str, method: str, route: str | None = None, needs_body: bool = False, key: str = "") -> None:
        @router.post("/{change_id}/" + (route or name))
        async def handler(change_id: str, request: Request) -> JSONResponse:
            session, refused = _refuse(request, write=True)
            if refused:
                return refused
            kwargs: dict[str, Any] = {}
            if needs_body:
                body, bad = await _read_object(request)
                if bad:
                    return bad
                kwargs = {"fields": body} if method == "edit" else {key: body.get(key, "")} if key else {}
                if method == "complete":
                    kwargs = {"results": body.get("results"), "note": body.get("note", "")}
                if method == "approve":
                    kwargs = {"seen_hash": body.get("seen_hash"), "step_up_at": _signed_in_at(session)}
                if method == "reject":
                    kwargs = {"reason": body.get("reason", "")}
                if method == "review":
                    kwargs = {"note": body.get("note", "")}
                if method == "rolled_back":
                    kwargs = {"note": body.get("note", "")}
            doc, bad = await _do(getattr(changes, method), change_id, **_who(session), **kwargs)
            if bad is not None:
                return bad
            extra = {"own_edit": True} if method == "approve" and doc["approvals"][-1].get("own_edit") else {}
            await audit.record(request, session, f"change_{name}", change_id, state=doc["state"], **extra)
            return _ok({"change_id": doc["change_id"], "state": doc["state"], "risk": doc["risk"], "plan_hash": doc["plan_hash"]})
        handler.__name__ = f"change_{method}"

    _simple("edit", "edit", needs_body=True)
    _simple("submit", "submit")
    _simple("cancel", "cancel")
    _simple("start", "start")
    _simple("close", "close")
    _simple("approve", "approve", needs_body=True)
    _simple("reject", "reject", needs_body=True)
    _simple("complete", "complete", needs_body=True)
    _simple("rolled-back", "rolled_back", needs_body=True)
    _simple("review", "review", needs_body=True)
    return router
