"""IT's side of the files that go with a ticket.

    GET    /api/v1/tickets/{id}/files                      what is attached and what the checker found
    GET    /api/v1/tickets/{id}/files/{file}               the file, as a download
    DELETE /api/v1/tickets/{id}/files/{file}
    GET    /api/v1/tickets/{id}/files/{file}/restore       formulas that look typed over, with the fix for each
    POST   /api/v1/tickets/{id}/files/{file}/restore       {cells: [{part, cell}]}: a new file with them put back
    POST   /api/v1/tickets/{id}/files/{file}/rescue        a new file from the parts of a damaged one that still read
    POST   /api/v1/tickets/{id}/files/{file}/share         {shared: bool}: let the reporter download a restored/rescued copy

Signed-in IT users on this machine; writes also need an allowed Origin.  A file comes
out only as an opaque download.  The audit log gets who did what to which file
(numbers and counts), never a name or content.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES
from floormon.work.rules import WorkError

log = logging.getLogger(__name__)


def create_router(*, service: Any, verifier: Any, allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/tickets")

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        if service.attachments is None:
            return None, _err("not_available", "files are not kept here", 404)
        return session, None

    async def _do(work: Any, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(work, *args), None
        except WorkError as exc:
            return None, _err(exc.code, f"files: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001 - disk or database trouble
            log.warning("files: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the files cannot be used", 500)

    @router.get("/{ticket_id}/files")
    async def listing(ticket_id: int, request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        found, bad = await _do(service.attachments.files, ticket_id)
        return bad or _ok({"files": found})

    @router.get("/{ticket_id}/files/{file_id}")
    async def download(ticket_id: int, file_id: str, request: Request):
        session, refused = _refuse(request, write=False)
        if refused:
            return refused
        found, bad = await _do(service.attachments.read, ticket_id, file_id)
        if bad is not None:
            return bad
        meta, data = found
        await audit.record(request, session, "file_download", str(ticket_id), file=file_id,
                           size=meta["size"], origin=meta["origin"])
        # Never shown inside the page, whatever it claims to be.
        return Response(data, media_type="application/octet-stream", headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(meta["name"], safe=""),
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    @router.delete("/{ticket_id}/files/{file_id}")
    async def remove(ticket_id: int, file_id: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        found, bad = await _do(service.attachments.delete, ticket_id, file_id)
        if bad is not None:
            return bad
        await audit.record(request, session, "file_delete", str(ticket_id), file=file_id)
        return _ok({"deleted": file_id})

    @router.get("/{ticket_id}/files/{file_id}/restore")
    async def offered(ticket_id: int, file_id: str, request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        found, bad = await _do(service.attachments.proposals, ticket_id, file_id)
        return bad or _ok(found)

    @router.post("/{ticket_id}/files/{file_id}/restore")
    async def restore(ticket_id: int, file_id: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        chosen = body.get("cells")
        if not isinstance(chosen, list) or not chosen or len(chosen) > 200 or not all(
                isinstance(c, dict) and isinstance(c.get("part"), str) and isinstance(c.get("cell"), str)
                for c in chosen):
            return _err("bad_request", "files: choose cells", 400)
        pairs = [(c["part"], c["cell"]) for c in chosen]
        found, bad = await _do(service.attachments.restore, ticket_id, file_id, pairs,
                               str(session.get("user_id")))
        if bad is not None:
            await audit.record(request, session, "file_restore", str(ticket_id), file=file_id,
                               result="failed", cells=len(pairs))
            return bad
        await audit.record(request, session, "file_restore", str(ticket_id), file=file_id,
                           result="ok", cells=len(pairs), made=found["id"])
        return _ok({"file": found}, status=201)

    @router.post("/{ticket_id}/files/{file_id}/share")
    async def share(ticket_id: int, file_id: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        on = body.get("shared", True)
        if type(on) is not bool:
            return _err("bad_request", "files: shared is true or false", 400)
        found, bad = await _do(service.attachments.share, ticket_id, file_id, on)
        if bad is not None:
            return bad
        await audit.record(request, session, "file_share", str(ticket_id), file=file_id, shared=on)
        return _ok({"file": found})

    @router.post("/{ticket_id}/files/{file_id}/rescue")
    async def rescue(ticket_id: int, file_id: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        found, bad = await _do(service.attachments.rescue, ticket_id, file_id, str(session.get("user_id")))
        if bad is not None:
            await audit.record(request, session, "file_rescue", str(ticket_id), file=file_id, result="failed")
            return bad
        await audit.record(request, session, "file_rescue", str(ticket_id), file=file_id, result="ok",
                           kept=found["kept"], lost=found["lost"], made=found["file"]["id"])
        return _ok(found, status=201)

    return router
