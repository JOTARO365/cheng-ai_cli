"""The AI's first look at a ticket, and IT's decision on it.

    GET  /api/v1/tickets/{id}/triage[?status=1]     what would be sent, and the last proposal
    POST /api/v1/tickets/{id}/triage                {include_status, note, seen}: one round
    GET  /api/v1/tickets/{id}/profile               the reporter's profile
    POST /api/v1/tickets/{id}/profile               {use | note | hide | show}
    POST /api/v1/tickets/{id}/triage/{triage_id}    {decision: approve|reject, reply, links_ok}

Signed-in IT users on this machine; writes also need an allowed Origin.  Nothing
is sent from here unless someone presses the button (the owner can also let new
tickets be sent by themselves, floormon.work.auto), and a personal subscription
answers its owner only (floormon.ai.service).  The audit log records who sent
which ticket to which provider and what was decided, never the text.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.ai import assistant, service as ai
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES, active_incidents, device_rows
from floormon.server.work_api import _plain
from floormon.work import session as session_rounds
from floormon.work import triage
from floormon.work.rules import WorkError
from floormon.work.service import WorkService

log = logging.getLogger(__name__)


def create_router(*, service: WorkService, store: Any, floor_data: dict, user_floors: Any,
                  verifier: Any, allowed_origins: frozenset[str],
                  printers: Any = None, addresses: Any = None,
                  approval: Any = None) -> APIRouter:
    router = APIRouter(prefix="/api/v1/tickets")
    limiter = assistant.Limiter()

    def _refuse(request: Request, *, write: bool) -> tuple[dict | None, JSONResponse | None]:
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _do(work: Any, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(work, *args), None
        except (WorkError, ai.AIError) as exc:
            return None, _err(exc.code, f"triage: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001 - e.g. the database is unreachable
            log.warning("triage: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    def _status_text() -> str:
        rows = device_rows(floor_data, user_floors, store)
        if printers is not None:              # what the printers themselves report
            rows = printers.annotate(rows)
        if addresses is not None:             # shared, changed or moved addresses
            rows = addresses.annotate(rows)
        return assistant.snapshot(rows, list(active_incidents(store)), datetime.now(timezone.utc))

    @router.get("/{ticket_id}/triage")
    async def look(ticket_id: int, request: Request, status: int = 0) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused

        def read() -> dict:
            found = service.triage.view(ticket_id)
            found["status_text"] = _status_text() if status else ""
            found["provider"] = ai.active_state(str(session.get("role")))
            return found

        found, bad = await _do(read)
        return bad if bad is not None else _ok(_plain(found))

    @router.post("/{ticket_id}/triage")
    async def ask(ticket_id: int, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        attach = body.get("include_status") is True
        note, seen = body.get("note", ""), body.get("seen")
        if not isinstance(note, str) or len(note) > session_rounds.NOTE_MAX or "\x00" in note:
            return _err("bad_request", "triage: bad note", 400)
        user = str(session.get("user_id"))
        role = str(session.get("role"))
        try:
            limiter.start(user)
        except ai.AIError as exc:
            return _err(exc.code, f"triage: {exc.code}", exc.status)
        try:
            def run() -> dict:
                text, devices = service.triage.prepare(ticket_id, note, seen)  # before sending
                answer = ai.converse(
                    role, [{"role": "user", "content": text}],
                    triage.system_prompt(_status_text() if attach else None, text),
                    "ticket_triage_with_status" if attach else "ticket_triage")
                proposal = triage.parse(answer["text"], devices)
                return service.triage.save(user, ticket_id, proposal, answer["provider"],
                                           answer["model"], attach, note)

            row, bad = await _do(run)
        finally:
            limiter.finish(user)
        if bad is not None:
            await audit.record(request, session, "ticket_triage", str(ticket_id),
                               result="failed", status_attached=attach)
            return bad
        await audit.record(request, session, "ticket_triage", str(ticket_id), result="ok",
                           provider=row["provider"], model=row["model"], verdict=row["verdict"],
                           step=row["action"], status_attached=attach, round=row["body"].get("round"))
        outcome = None
        if approval is not None:              # the level the owner set may settle it now
            outcome, bad = await _do(approval.consider, row["ticket_id"], row)
            if outcome and outcome["done"]:
                found, bad = await _do(service.triage.view, ticket_id)
                row = found["proposal"] if found else row
        return _ok(_plain({"proposal": row, "auto": outcome}), status=201)

    @router.get("/{ticket_id}/profile")
    async def profile(ticket_id: int, request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        if service.profiles is None:
            return _err("not_found", "profiles are not set up", 404)
        found, bad = await _do(service.profiles.view, ticket_id)
        return bad if bad is not None else _ok(_plain(found))

    @router.post("/{ticket_id}/profile")
    async def change_profile(ticket_id: int, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        if service.profiles is None:
            return _err("not_found", "profiles are not set up", 404)
        body, bad = await _read_object(request)
        if bad:
            return bad
        changed, bad = await _do(service.profiles.change, ticket_id, body)
        if bad is not None:
            return bad
        await audit.record(request, session, "profile_change", str(ticket_id),
                           changed=",".join(changed))
        found, bad = await _do(service.profiles.view, ticket_id)
        return bad if bad is not None else _ok(_plain(found))

    @router.post("/{ticket_id}/triage/{triage_id}")
    async def decide(ticket_id: int, triage_id: int, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        done, bad = await _do(service.triage.decide, str(session.get("user_id")), ticket_id,
                              triage_id, body.get("decision"), body.get("reply"),
                              body.get("links_ok") is True)
        if bad is not None:
            return bad
        row, edited = done
        await audit.record(request, session, "triage_decide", str(ticket_id),
                           decision=row["status"], step=row["action"], edited=edited,
                           link=triage.has_link(row["reply"]))
        return _ok(_plain({"proposal": row}))

    return router
