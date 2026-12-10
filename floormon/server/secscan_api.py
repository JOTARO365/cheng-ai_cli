"""The security page's scan.

    GET  /api/v1/secscan             the models that may review, whether AI is on, the last result
    POST /api/v1/secscan/preview     {scopes}: exactly what would be sent to the AI
    POST /api/v1/secscan/run         {scopes, provider, hash}: scan; without a provider no AI is asked
    POST /api/v1/secscan/ticket      {at, list: "sure"|"maybe", index, title}: a ticket for one line

Only the owner and an IT administrator, on this machine; writes need an allowed Origin.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.hardening import switches
from floormon.origin import is_origin_allowed
from floormon.secscan.service import ScanError, SecScan
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.work import rules as work_rules

log = logging.getLogger(__name__)


def create_router(*, scan: SecScan, work: Any, verifier: Any, allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/secscan")

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in work_rules.APPROVER_ROLES:
            return None, _err("forbidden", "the owner or an IT administrator only", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _do(call: Any, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(call, *args), None
        except ScanError as exc:
            return None, _err(exc.code, f"scan: {exc.code}", exc.status)
        except work_rules.WorkError as exc:
            return None, _err(exc.code, f"work: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001 - never leak details
            log.warning("secscan: failed: %s", type(exc).__name__)
            return None, _err("scan_failed", "the scan failed", 500)

    @router.get("")
    async def overview(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused
        models, bad = await _do(scan.models, session["role"])
        return bad or _ok({"models": models, "ai_on": switches.ai_on(), "last": scan.last()})

    @router.post("/preview")
    async def preview(request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        shown, bad = await _do(scan.preview, body.get("scopes"))
        return bad or _ok(shown)

    @router.post("/run")
    async def run(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        result, bad = await _do(scan.run, session["role"], body.get("scopes"),
                                body.get("provider"), body.get("hash"))
        if bad:
            return bad
        await audit.record(request, session, "security_scan", "system", sure=len(result["sure"]),
                           maybe=len(result["maybe"]), ai=result["ai"]["used"])
        return _ok(result)

    @router.post("/ticket")
    async def ticket(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        last = scan.last() or {}
        which, index, title = body.get("list"), body.get("index"), body.get("title")
        rows = last.get(which) if which in ("sure", "maybe") else None
        if rows is None or type(index) is not int or not 0 <= index < len(rows) or not isinstance(title, str):
            return _err("no_such_finding", "that line is not in the last result", 404)
        if body.get("at") != last["at"]:                    # scanned again since it was shown
            return _err("result_changed", "there is a newer result", 409)
        row = rows[index]
        # All IT staff read tickets; who has a weak account is for the owner and IT admin.
        where = "(see the security scan page)" if row.get("private") else row.get("where", "")
        detail = f"Security scan {last['at']}\n{where}\n{row.get('check') or row.get('detail', '')}"
        data = {"title": title.strip()[:120] or "Security scan", "detail": detail[:2000],
                "priority": "P2" if row.get("severity") == "high" else "P3"}
        made, bad = await _do(work.open_ticket, str(session.get("user_id")), data)
        if bad:
            return bad
        await audit.record(request, session, "security_scan_ticket", str(made[0]["ticket_id"]))
        return _ok({"ticket_id": made[0]["ticket_id"]}, status=201)

    return router
