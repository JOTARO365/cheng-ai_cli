"""The executive report over HTTP (docs/REPORT.md).

    GET  /api/v1/report?days=30              the numbers (JSON) and the current settings
    GET  /api/v1/report/view?days=30&lang=th the report as a printable page (save as PDF from the browser)
    GET  /api/v1/report/export.csv?days=30   the same numbers as a spreadsheet
    GET  /api/v1/report/saved                the copies saved when a scheduled report went out
    GET  /api/v1/report/saved/{name}         one saved copy (YYYY-MM-DD.html or .csv)
    POST /api/v1/report/settings             {schedule, weekday, hour, days, lang, currency, unit_costs}

Signed-in owner or IT administrator on this machine; writes need an allowed Origin.  The page is served with a
policy that allows no script and no outside resource.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from floormon.origin import is_origin_allowed
from floormon.report import render
from floormon.report.service import PERIODS, ReportError, Reports
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.work import rules as work_rules

log = logging.getLogger(__name__)
PAGE_HEADERS = {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
                "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def create_router(*, reports: Reports, verifier: Any, allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/report")

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in work_rules.APPROVER_ROLES:
            return None, _err("forbidden", "owner or IT administrator sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _do(call: Any, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(lambda: call(*args)), None
        except ReportError as exc:
            return None, _err(exc.code, f"report: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("report: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the report could not be made", 500)

    def _days(value: str | None) -> int | None:
        try:
            return int(value) if value else None
        except ValueError:
            return -1

    @router.get("")
    async def numbers(request: Request, days: str | None = None) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        report, bad = await _do(reports.make, _days(days))
        if bad is not None:
            return bad
        return _ok({"report": report, "settings": reports.settings(), "periods": list(PERIODS)})

    @router.get("/view")
    async def page(request: Request, days: str | None = None, lang: str = "") -> Response:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        report, bad = await _do(reports.make, _days(days))
        if bad is not None:
            return bad
        language = lang if lang in render.TEXT else reports.settings()["lang"]
        return Response(content=render.to_html(report, language), media_type="text/html; charset=utf-8", headers=PAGE_HEADERS)

    @router.get("/export.csv")
    async def export(request: Request, days: str | None = None, lang: str = "") -> Response:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused
        report, bad = await _do(reports.make, _days(days))
        if bad is not None:
            return bad
        language = lang if lang in render.TEXT else reports.settings()["lang"]
        await audit.record(request, session, "report_export", "csv")
        return Response(content="﻿" + render.to_csv(report, language), media_type="text/csv; charset=utf-8",
                        headers={**PAGE_HEADERS, "Content-Disposition": 'attachment; filename="vissanix-report.csv"'})

    @router.get("/saved")
    async def saved(request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        names, bad = await _do(reports.saved)
        return bad if bad is not None else _ok({"saved": names})

    @router.get("/saved/{name}")
    async def one(name: str, request: Request) -> Response:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        text, bad = await _do(reports.read_saved, name)
        if bad is not None:
            return bad
        kind = "text/csv" if name.endswith(".csv") else "text/html"
        return Response(content=text, media_type=f"{kind}; charset=utf-8", headers=PAGE_HEADERS)

    @router.post("/settings")
    async def settings(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        found, bad = await _do(reports.change, body)
        if bad is not None:
            return bad
        await audit.record(request, session, "report_settings", "schedule", schedule=found["schedule"])
        return _ok(found)

    return router
