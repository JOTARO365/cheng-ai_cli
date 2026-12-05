"""Problem management over HTTP (docs/PROBLEM.md).

    GET  /api/v1/problems                       the board and the numbers                           IT roles, owner
    GET  /api/v1/problems/known-errors?subject= known errors with their workaround (what to tell people)
    GET  /api/v1/problems/candidates            repeated patterns no open problem covers yet
    GET  /api/v1/problems/{id}                  one problem with its links and events
    POST /api/v1/problems                       {title, description, subject}                      IT staff
    POST /api/v1/problems/from-signal           {key}   counts and links are read from the system, not from the request
    POST /api/v1/problems/{id}/link             {incidents:[uuid], tickets:[int]}
    POST /api/v1/problems/{id}/investigate      {owner}
    POST /api/v1/problems/{id}/cause            {root_cause, workaround}
    POST /api/v1/problems/{id}/known-error      cause and workaround must both be written
    POST /api/v1/problems/{id}/confirm-cause    {evidence}   an administrator who did not write the cause
    POST /api/v1/problems/{id}/resolve          {fix_change} or {fix_note}
    POST /api/v1/problems/{id}/close | reject   administrators ({reason} for reject)

Signed-in users on this machine; writes need an allowed Origin.  What a person writes here is shown as
text and never run.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.origin import is_origin_allowed
from floormon.problem.service import WRITERS, ProblemError, Problems
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object

log = logging.getLogger(__name__)
SEE = ("it_staff", "it_admin", "owner")


def create_router(*, problems: Problems, verifier: Any, allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/problems")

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
        except ProblemError as exc:
            return None, _err(exc.code, f"problem: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("problems: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    def _who(session: dict) -> dict:
        return {"by": str(session.get("user_id")), "role": str(session.get("role"))}

    @router.get("")
    async def board(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused
        ready, bad = await _do(problems.ready)
        if bad is not None or not ready:
            return _ok({"ready": False, "problems": []})
        _, bad = await _do(problems.sweep)
        if bad is not None:
            return bad
        rows, bad = await _do(problems.board)
        if bad is not None:
            return bad
        stats, bad = await _do(problems.statistics)
        if bad is not None:
            return bad
        return _ok({"ready": True, "me": {"sub": session.get("user_id"), "role": session.get("role")},
                    "can_write": session.get("role") in WRITERS, "problems": rows, "statistics": stats})

    @router.get("/known-errors")
    async def known(request: Request, subject: str = "") -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        rows, bad = await _do(problems.known_errors, subject[:80])
        return bad if bad is not None else _ok({"known_errors": rows})

    @router.get("/candidates")
    async def candidates(request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        rows, bad = await _do(problems.candidates)
        return bad if bad is not None else _ok({"candidates": rows})

    @router.get("/{problem_id}")
    async def one(problem_id: str, request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        doc, bad = await _do(problems.get, problem_id)
        return bad if bad is not None else _ok(doc)

    @router.post("")
    async def create(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        doc, bad = await _do(problems.create, fields=body, **_who(session))
        if bad is not None:
            return bad
        await audit.record(request, session, "problem_created", doc["problem_id"])
        return _ok(doc, status=201)

    @router.post("/from-signal")
    async def from_signal(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        doc, bad = await _do(problems.from_signal, key=body.get("key"), **_who(session))
        if bad is not None:
            return bad
        await audit.record(request, session, "problem_created", doc["problem_id"], signal=doc["signal_key"])
        return _ok(doc, status=201)

    def _action(route: str, method: str, fields: tuple[tuple[str, str, Any], ...] = ()) -> None:
        """A POST that calls one service method with some fields from the body."""
        @router.post("/{problem_id}/" + route)
        async def handler(problem_id: str, request: Request) -> JSONResponse:
            session, refused = _refuse(request, write=True)
            if refused:
                return refused
            kwargs: dict[str, Any] = {}
            if fields:
                body, bad = await _read_object(request)
                if bad:
                    return bad
                kwargs = {arg: body.get(name, default) for name, arg, default in fields}
            doc, bad = await _do(getattr(problems, method), problem_id, **_who(session), **kwargs)
            if bad is not None:
                return bad
            await audit.record(request, session, f"problem_{method}", problem_id, state=doc["state"])
            return _ok({"problem_id": doc["problem_id"], "state": doc["state"]})
        handler.__name__ = f"problem_{method}"

    _action("link", "link", (("incidents", "incidents", []), ("tickets", "tickets", [])))
    _action("investigate", "investigate", (("owner", "owner", ""),))
    _action("cause", "note_cause", (("root_cause", "root_cause", None), ("workaround", "workaround", "")))
    _action("known-error", "known_error")
    _action("confirm-cause", "confirm_cause", (("evidence", "evidence", None),))
    _action("resolve", "resolve", (("fix_change", "fix_change", ""), ("fix_note", "fix_note", "")))
    _action("close", "close")
    _action("reject", "reject", (("reason", "reason", None),))
    return router
