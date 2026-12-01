"""File Doctor: what is wrong with a file somebody brings to IT.

    GET  /api/v1/filedoctor                 whether the checker is built
    POST /api/v1/filedoctor/check           the file as the body, its name in X-File-Name

Signed-in IT users on this machine with an allowed Origin.  The file is held in
memory, passed to the separate checker program (floormon.sandbox) and never
written to disk.  The audit log gets the name, size and outcome, never content.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import unquote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.origin import is_origin_allowed
from floormon.sandbox import runner
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok
from floormon.server.monitor_api import IT_ROLES
from floormon.work.triage import clean

log = logging.getLogger(__name__)

AT_ONCE = 2
NAME_MAX = 150


def create_router(*, verifier: Any, allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/filedoctor")
    busy = 0

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    @router.get("")
    async def state(request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        return refused or _ok({"available": runner.program() is not None,
                               "size_max": runner.SIZE_MAX})

    @router.post("/check")
    async def check(request: Request) -> JSONResponse:
        nonlocal busy
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/octet-stream":
            return _err("bad_request", "send the file itself", 400)
        name = clean(unquote(request.headers.get("x-file-name", ""))[:600], NAME_MAX)
        name = name.replace("\\", "/").rsplit("/", 1)[-1]
        if not name:
            return _err("name_required", "which file", 400)
        if busy >= AT_ONCE:
            return _err("busy", "other files are being checked", 429)
        busy += 1
        try:
            data = bytearray()
            async for chunk in request.stream():
                data.extend(chunk)
                if len(data) > runner.SIZE_MAX:
                    return _err("file_too_large", "larger than 20 MB", 413)
            try:
                report = await asyncio.to_thread(runner.check, bytes(data), name)
            except runner.CheckError as exc:
                await audit.record(request, session, "file_doctor", name, result=exc.code,
                                   size=len(data))
                return _err(exc.code, f"filedoctor: {exc.code}", exc.status)
            except Exception as exc:  # noqa: BLE001
                log.warning("filedoctor failed: %s", type(exc).__name__)
                return _err("checker_failed", "that did not work", 500)
        finally:
            busy -= 1
        problems = sum(f["severity"] == "bad" for f in report["findings"])
        await audit.record(request, session, "file_doctor", name, result="checked", size=len(data),
                           kind=report["kind"], problems=problems)
        return _ok({"name": name, **report})

    return router
