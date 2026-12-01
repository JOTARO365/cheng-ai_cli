"""Approved work on staff computers: the IT side.

    GET  /api/v1/computers                       computers and the runbooks, with their text
    POST /api/v1/computers {name}                -> a one-time registration code
    POST /api/v1/computers/{id}/code | /revoke
    GET  /api/v1/jobs[?ticket=N]
    POST /api/v1/tickets/{id}/jobs {computer_id, runbook, reason}      ask
    POST /api/v1/jobs/{id}/decision {decision: approve|reject|cancel, note}

Signed-in IT users on this machine; writes also need an allowed Origin.  Only
approvers add or remove computers and approve work.  The agents talk to the
staff door (floormon.lan), never to these routes.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.origin import is_origin_allowed
from floormon.remote import catalogue
from floormon.remote.service import RemoteService
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES
from floormon.server.work_api import _fresh, _listed, _plain
from floormon.work import notices, rules

log = logging.getLogger(__name__)


def create_router(*, remote: RemoteService, verifier: Any, allowed_origins: frozenset[str],
                  lan_url: Any = "") -> APIRouter:
    router = APIRouter(prefix="/api/v1")

    def _door() -> str:
        """Where the agents go now: the staff door can be switched while we run."""
        return lan_url() if callable(lan_url) else lan_url

    def _refuse(request: Request, *, write: bool, manage: bool = False):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if manage and session.get("role") not in rules.APPROVER_ROLES:
            return None, _err("not_an_approver", "an administrator does this", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _do(work: Any, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(work, *args), None
        except rules.WorkError as exc:
            return None, _err(exc.code, f"remote: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001 - e.g. the database is unreachable
            log.warning("remote: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    @router.get("/computers")
    async def computers(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused

        def read() -> dict:
            rows, ready = _listed(remote.computers)
            return {"ready": ready, "computers": rows, "runbooks": catalogue.listed(),
                    "server": _door(), "manage": session.get("role") in rules.APPROVER_ROLES}

        found, bad = await _do(read)
        return bad if bad is not None else _ok(_plain(found))

    @router.post("/computers")
    async def add(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True, manage=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        if not _door():
            return _err("lan_off", "start with --lan first", 409)
        done, bad = await _do(remote.add_computer, str(session.get("user_id")), body.get("name"))
        if bad is not None:
            return bad
        computer, code = done
        await audit.record(request, session, "computer_add", computer["name"])
        return _ok(_plain({"computer": computer, "code": code, "server": _door()}), status=201)

    @router.post("/computers/{computer_id}/code")
    async def new_code(computer_id: int, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True, manage=True)
        if refused:
            return refused
        if not _door():
            return _err("lan_off", "start with --lan first", 409)
        done, bad = await _do(remote.new_code, computer_id)
        if bad is not None:
            return bad
        computer, code = done
        await audit.record(request, session, "computer_code", computer["name"])
        return _ok(_plain({"computer": computer, "code": code, "server": _door()}), status=201)

    @router.post("/computers/{computer_id}/revoke")
    async def revoke(computer_id: int, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True, manage=True)
        if refused:
            return refused
        computer, bad = await _do(remote.revoke, computer_id)
        if bad is not None:
            return bad
        await audit.record(request, session, "computer_revoke", computer["name"])
        return _ok(_plain({"computer": computer}))

    @router.get("/jobs")
    async def jobs(request: Request, ticket: int | None = None) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused

        def read() -> dict:
            rows, ready = _listed(remote.jobs, str(session.get("user_id")),
                                  str(session.get("role")), _fresh(session), ticket)
            return {"ready": ready, "jobs": rows}

        found, bad = await _do(read)
        return bad if bad is not None else _ok(_plain(found))

    @router.post("/tickets/{ticket_id}/jobs")
    async def ask(ticket_id: int, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        actor = str(session.get("user_id"))
        job, bad = await _do(remote.request, actor, ticket_id, body.get("computer_id"),
                             body.get("runbook"), body.get("reason"))
        if bad is not None:
            return bad
        await audit.record(request, session, "job_request", str(job["job_id"]),
                           ticket=ticket_id, computer=job["computer"], step=job["runbook"])
        notices.send(request.app.state, "job_requested", {
            "ticket": ticket_id, "computer": job["computer"], "runbook": job["runbook"],
            "by": actor})
        return _ok(_plain({"job": job}), status=201)

    @router.post("/jobs/{job_id}/decision")
    async def decide(job_id: int, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        actor = str(session.get("user_id"))
        job, bad = await _do(remote.decide, actor, str(session.get("role")), _fresh(session),
                             job_id, body.get("decision"), body.get("note"))
        if bad is not None:
            return bad
        await audit.record(request, session, "job_decide", str(job_id), decision=job["status"],
                           ticket=job["ticket_id"], computer=job["computer"], step=job["runbook"],
                           own_request=job["self_approved"], runbook_sha=job["sha256"])
        if job["self_approved"] and job["status"] == "approved":
            notices.send(request.app.state, "job_self", {
                "ticket": job["ticket_id"], "computer": job["computer"],
                "runbook": job["runbook"], "by": actor})
        return _ok(_plain({"job": job}))

    return router
