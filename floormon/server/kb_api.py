"""The knowledge page: guides IT reviews, and notes on what fixed closed tickets.

    GET  /api/v1/knowledge[?q=]
    POST /api/v1/knowledge/guides                    {title, keywords, symptoms, steps, staff_message}
    POST /api/v1/knowledge/guides/{id}               new text: a draft again
    POST /api/v1/knowledge/guides/{id}/review        {edited_at}   (owner or IT administrator)
    POST /api/v1/knowledge/guides/{id}/retire                      (owner or IT administrator)
    POST /api/v1/knowledge/cases                     {ticket_id, resolution, guide_id}
    POST /api/v1/knowledge/cases/{id}/review         {use: true|false}  (owner or IT administrator)

Signed-in IT users on this machine; writes also need an allowed Origin.  The
audit log gets numbers and titles, never the text.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.kb.book import KnowledgeBook, KnowledgeError
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES
from floormon.server.work_api import _plain
from floormon.work import rules
from floormon.work.service import WorkService

log = logging.getLogger(__name__)

WAITING_SHOWN = 20


def create_router(*, book: KnowledgeBook, work: WorkService, verifier: Any,
                  allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/knowledge")

    def _refuse(request: Request, *, write: bool, approve: bool = False):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if approve and session.get("role") not in rules.APPROVER_ROLES:
            return None, _err("not_an_approver", "an administrator does this", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _do(call: Any, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(call, *args), None
        except (KnowledgeError, rules.WorkError) as exc:
            return None, _err(exc.code, f"knowledge: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("knowledge: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    def _waiting() -> list[dict]:
        """Finished tickets nobody has written a note about."""
        if not work.repo.ready():
            return []
        noted = book.noted_tickets()
        found = [t for t in work.repo.list_tickets(True, 300)
                 if t["status"] == "done" and t["ticket_id"] not in noted]
        found.sort(key=lambda t: -t["ticket_id"])
        return [{"ticket_id": t["ticket_id"], "title": t["title"], "closed_at": t["closed_at"]}
                for t in found[:WAITING_SHOWN]]

    async def _listed(session: dict, query: str = "", **extra: Any) -> JSONResponse:
        def read() -> dict:
            return {**book.listed(query), "waiting": _waiting()}

        found, bad = await _do(read)
        if bad is not None:
            return bad
        return _ok(_plain({**found, **extra,
                           "can_review": session.get("role") in rules.APPROVER_ROLES}))

    @router.get("")
    async def look(request: Request, q: str = "") -> JSONResponse:
        session, refused = _refuse(request, write=False)
        return refused or await _listed(session, q)

    async def _write(request: Request, action: str, call: Any, *, approve: bool = False) -> JSONResponse:
        session, refused = _refuse(request, write=True, approve=approve)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        done, bad = await _do(call, str(session.get("user_id")), body)
        if bad is not None:
            return bad
        target, facts = done
        await audit.record(request, session, action, str(target), **facts)
        return await _listed(session, saved=target)

    @router.post("/guides")
    async def add(request: Request) -> JSONResponse:
        return await _write(request, "guide_save",
                            lambda actor, body: (book.save_guide(actor, body), {}))

    @router.post("/guides/{number}")
    async def change(number: int, request: Request) -> JSONResponse:
        return await _write(request, "guide_save",
                            lambda actor, body: (book.save_guide(actor, body, number), {}))

    @router.post("/guides/{number}/review")
    async def review(number: int, request: Request) -> JSONResponse:
        return await _write(request, "guide_review", lambda actor, body: (
            number, {"item": book.review(actor, number, body.get("edited_at"))}), approve=True)

    @router.post("/guides/{number}/retire")
    async def retire(number: int, request: Request) -> JSONResponse:
        return await _write(request, "guide_retire", lambda actor, body: (
            number, {"item": book.retire(number)}), approve=True)

    @router.post("/cases")
    async def case(request: Request) -> JSONResponse:
        def record(actor: str, body: dict) -> tuple[int, dict]:
            number = body.get("ticket_id")
            if type(number) is not int:
                raise KnowledgeError("bad_request")
            ticket = work.repo.get_ticket(number) if work.repo.ready() else None
            if ticket is None:
                raise KnowledgeError("not_found", 404)
            made = book.add_case(actor, ticket, body.get("resolution"), body.get("guide_id"))
            return made, {"ticket": number}

        return await _write(request, "case_note", record)

    @router.post("/cases/{number}/review")
    async def review_case(number: int, request: Request) -> JSONResponse:
        def decide(actor: str, body: dict) -> tuple[int, dict]:
            use = body.get("use")
            if type(use) is not bool:
                raise KnowledgeError("bad_request")
            return number, {"item": book.review_case(actor, number, use), "use": use}

        return await _write(request, "case_review", decide, approve=True)

    return router
