"""Department administration over HTTP (T-82; docs/DEPARTMENTS.md).

    GET  /api/v1/departments/policy     the departments, the templates, and the last canary result
    POST /api/v1/departments/request    {kind, id, name?, data_class?, isolation?}  asks for a new department (R3, nothing changes yet)
    POST /api/v1/departments/apply      {approval_id, kind, id, name?, data_class?, isolation?}  after the approval: writes the row
    POST /api/v1/departments/canary     runs the cross-department search test on a throw-away copy

An IT administrator only, on this machine.  Nothing here changes a department directly: an edit is a request that the owner or
another IT administrator approves on the approvals page, and it has no effect before that.  The page shows the policy as it is in the
file (tools, model, tunnel); it shows no key or password because the file holds none.  Usage and budget per department are not
measured yet, so the page does not show numbers for them."""
from __future__ import annotations

import asyncio
import logging
import tempfile
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.approvals.service import ApprovalError
from floormon.departments.core import DeptConfig, DeptError, load_departments
from floormon.departments.templates import TEMPLATES, TemplateError, apply_add, build_department, request_add, run_canary
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object

log = logging.getLogger(__name__)
ADMIN = "it_admin"
FIELDS = ("name", "data_class", "isolation")


def create_router(*, config_file: Path, commands: Path, approvals: Any, verifier: Any, allowed_origins: frozenset[str],
                  members: Callable[[], dict[str, int]] = lambda: {}, dev_mode: bool = False) -> APIRouter:
    router = APIRouter(prefix="/api/v1/departments")
    state: dict[str, Any] = {"canary": None}

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") != ADMIN:
            return None, _err("forbidden", "IT administrator sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        if write and approvals is None:
            return None, _err("approvals_off", "approvals are not available", 503)
        return session, None

    def _config() -> tuple[DeptConfig | None, str]:
        if not config_file.is_file():
            return None, "no_file"
        try:
            return load_departments(config_file, dev_mode=dev_mode), ""
        except DeptError as err:
            return None, err.args[0]
        except Exception:  # noqa: BLE001
            return None, "unreadable"

    def _row(d: Any, counts: dict[str, int]) -> dict:
        return {"id": d.id, "name": d.name, "data_class": d.data_class, "isolation": d.isolation, "tools": list(d.tools), "llm": d.llm,
                "tunnel": d.tunnel, "accepts_from": sorted(d.accepts_from), "members": int(counts.get(d.id, 0))}

    def _overrides(body: dict) -> dict:
        return {k: body[k] for k in FIELDS if k in body}

    def _build(body: dict, config: DeptConfig | None) -> tuple[str, dict]:
        kind = body.get("kind")
        if kind not in TEMPLATES:
            raise TemplateError("unknown_template")
        return kind, build_department(kind, body.get("id"), _overrides(body), existing=config, dev_mode=dev_mode)

    @router.get("/policy")
    async def overview(request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        config, why = _config()
        try:
            counts = members()
        except Exception:  # noqa: BLE001 - the page still lists the departments
            counts = {}
        rows = [_row(d, counts) for d in config.departments.values()] if config else []
        return _ok({"departments": rows, "problem": why, "templates": list(TEMPLATES), "canary": state["canary"],
                    "measured": {"usage": False, "budget": False}})

    @router.post("/request")
    async def ask(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        config, why = _config()
        if why not in ("", "no_file"):
            return _err("config_" + why, "departments.yaml is not usable", 409)
        try:
            kind, row = _build(body, config)
        except TemplateError as err:
            return _err(err.args[0], "that department cannot be built", 400)
        try:
            made = await asyncio.to_thread(request_add, approvals, requester=str(session.get("user_id")), role=ADMIN, kind=kind, row=row)
        except ApprovalError as err:
            return _err(err.code, f"approvals: {err.code}", err.status)
        await audit.record(request, session, "department_request", row["id"], kind=kind)
        return _ok({"approval_id": made.get("approval_id") or made.get("id"), "department": row["id"]}, status=201)

    @router.post("/apply")
    async def apply(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        approval_id = body.get("approval_id")
        if not isinstance(approval_id, str) or not approval_id or len(approval_id) > 64:
            return _err("bad_approval", "approval_id missing", 400)
        config, why = _config()
        if why not in ("", "no_file"):
            return _err("config_" + why, "departments.yaml is not usable", 409)
        try:
            kind, row = _build(body, config)
        except TemplateError as err:
            return _err(err.args[0], "that department cannot be built", 400)
        try:
            await asyncio.to_thread(apply_add, approvals, approval_id, kind=kind, row=row, config_file=config_file, commands=commands)
        except ApprovalError as err:
            return _err(err.code, f"approvals: {err.code}", err.status)
        await audit.record(request, session, "department_add", row["id"], kind=kind)
        return _ok({"department": row["id"], "next": "a person runs provision_dept.ps1"}, status=201)

    @router.post("/canary")
    async def canary(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        config, why = _config()
        if config is None:
            return _err("config_" + (why or "none"), "no usable departments.yaml", 409)

        def _run() -> dict:
            with tempfile.TemporaryDirectory(prefix="canary-") as tmp:                  # a copy: the real documents are never touched
                return run_canary(config, Path(tmp))

        try:
            result = await asyncio.to_thread(_run)
        except Exception as exc:  # noqa: BLE001
            log.warning("departments: canary failed: %s", type(exc).__name__)
            return _err("canary_failed", "the test could not run", 500)
        from datetime import datetime, timezone
        state["canary"] = {**result, "at": datetime.now(timezone.utc).isoformat()}
        await audit.record(request, session, "department_canary", "all", passed=bool(result["passed"]))
        return _ok(state["canary"])

    return router
