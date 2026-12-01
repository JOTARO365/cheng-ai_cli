"""The asset register and the address ranges.

    GET  /api/v1/assets
    POST /api/v1/assets                      {key, fields}         ("" key: a new asset)
    POST /api/v1/assets/remove               {key}
    POST /api/v1/assets/import               {csv, apply}
    GET  /api/v1/assets/export.csv
    POST /api/v1/assets/ranges               {name, addresses, dept, kinds, reserved}
    POST /api/v1/assets/ranges/{id}/remove
    POST /api/v1/assets/ranges/{id}/suggest

Signed-in IT users on this machine; writes need an allowed Origin.  Ranges,
removing and importing are for the owner or an IT administrator.  The audit log
records which asset or range, never the details.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from floormon.accounts.service import DEPARTMENTS
from floormon.assets.plan import AssetError
from floormon.assets.register import AssetBook
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES
from floormon.userfloors.model import DEVICE_TYPES
from floormon.work import rules

log = logging.getLogger(__name__)


def create_router(*, book: AssetBook, ask: Callable[[str], str | None], verifier: Any,
                  allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/assets")

    def _refuse(request: Request, *, write: bool, approve: bool = False):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        if approve and session.get("role") not in rules.APPROVER_ROLES:
            return None, _err("not_an_approver", "an administrator does this", 403)
        return session, None

    async def _do(call: Any, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(call, *args), None
        except AssetError as exc:
            return None, _err(exc.code, f"assets: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("assets: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    async def _shown(session: dict, **extra: Any) -> JSONResponse:
        found, bad = await _do(book.view)
        if bad is not None:
            return bad
        return _ok({**found, **extra, "departments": list(DEPARTMENTS), "kinds": list(DEVICE_TYPES),
                    "can_manage": session.get("role") in rules.APPROVER_ROLES})

    @router.get("")
    async def look(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        return refused or await _shown(session)

    @router.get("/export.csv")
    async def export(request: Request) -> Response:
        session, refused = _refuse(request, write=False, approve=True)
        if refused:
            return refused
        text, bad = await _do(book.export_csv)
        if bad is not None:
            return bad
        await audit.record(request, session, "asset_export", "register")
        return Response(text.encode("utf-8"), media_type="text/csv; charset=utf-8", headers={
            "Content-Disposition": 'attachment; filename="vissanic-assets.csv"',
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    async def _write(request: Request, action: str, call: Any, *, approve: bool) -> JSONResponse:
        session, refused = _refuse(request, write=True, approve=approve)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        done, bad = await _do(call, body)
        if bad is not None:
            return bad
        target, facts, extra = done
        await audit.record(request, session, action, str(target), **facts)
        return await _shown(session, **extra)

    @router.post("")
    async def save(request: Request) -> JSONResponse:
        def call(body: dict):
            key = book.save(body.get("key"), body.get("fields"))
            return key, {}, {"saved": key}

        return await _write(request, "asset_save", call, approve=False)

    @router.post("/remove")
    async def remove(request: Request) -> JSONResponse:
        def call(body: dict):
            name = book.remove(body.get("key"))
            return body.get("key"), {"item": name}, {}

        return await _write(request, "asset_remove", call, approve=True)

    @router.post("/import")
    async def load(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True, approve=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        done, bad = await _do(book.import_csv, body.get("csv"), body.get("apply") is True)
        if bad is not None:
            return bad
        if done["applied"]:
            await audit.record(request, session, "asset_import", "register",
                               added=done["added"], changed=done["changed"])
        return await _shown(session, imported=done)

    @router.post("/ranges")
    async def add_range(request: Request) -> JSONResponse:
        def call(body: dict):
            item = book.add_range(body)
            return item["id"], {"item": item["name"], "first": item["first"], "last": item["last"]}, {}

        return await _write(request, "range_add", call, approve=True)

    @router.post("/ranges/{number}/remove")
    async def remove_range(number: int, request: Request) -> JSONResponse:
        return await _write(request, "range_remove",
                            lambda body: (number, {"item": book.remove_range(number)}, {}), approve=True)

    @router.post("/ranges/{number}/suggest")
    async def suggest(number: int, request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=True)
        if refused:
            return refused
        found, bad = await _do(book.suggest, number, ask)
        return bad if bad is not None else _ok(found)

    return router
