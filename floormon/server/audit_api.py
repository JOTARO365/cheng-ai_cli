"""Device Audit over HTTP (docs/AUDIT_DEVICES.md).

    GET  /api/v1/audit                  the scope (or why there is none), the last report, the run history, the asset list
    POST /api/v1/audit/run              the owner or an IT administrator; one run at a time, in the background
    POST /api/v1/audit/ticket           {index}   a repair ticket for one finding of the last report (IT)

Signed-in IT users on this machine; writes need an allowed Origin.  A run only reads: it looks at hosts inside the
written scope and never tries a password.  The report is a map of the network and its weak points, so it is for IT only."""
from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.audit import Audit, AuditError, ScopeError, load_scope
from floormon.audit.sources import RealNetwork
from floormon.audit.store import AuditStore
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES
from floormon.work import rules as work_rules

log = logging.getLogger(__name__)
PRIORITY = {"high": "P2", "medium": "P3", "low": "P4", "info": "P4"}


def create_router(*, scope_file: Path, store: AuditStore, registered: Callable[[], list[dict]], work: Any, verifier: Any,
                  allowed_origins: frozenset[str], network: Any = None, zone_of: Callable[[str], str] = lambda ip: "") -> APIRouter:
    router = APIRouter(prefix="/api/v1/audit")
    state = {"running": False, "error": ""}
    lock = threading.Lock()

    def _refuse(request: Request, *, write: bool, admin: bool = False):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        if admin and session.get("role") not in work_rules.APPROVER_ROLES:
            return None, _err("forbidden", "the owner or an IT administrator only", 403)
        return session, None

    def _scope() -> dict:
        try:
            s = load_scope(scope_file)
        except ScopeError as err:
            return {"ok": False, "error": err.args[0]}
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "scope_unreadable"}
        return {"ok": True, "networks": [str(n) for n in s.networks], "approved_by": s.approved_by, "approved_on": s.approved_on.isoformat(),
                "max_hosts": s.max_hosts, "per_second": s.per_second}

    def _worker() -> None:
        try:
            scope = load_scope(scope_file)
            rows = [{"device_id": r["id"], "ip": r.get("ip", ""), "mac": r.get("mac", "")} for r in registered() if r.get("ip")]
            report = Audit(scope, network or RealNetwork(), zone_of=zone_of).run(rows, store.last())
            store.add(report)
            state["error"] = ""
        except (ScopeError, AuditError) as err:
            state["error"] = err.args[0]
        except Exception as exc:  # noqa: BLE001
            log.warning("audit: run failed: %s", type(exc).__name__)
            state["error"] = "run_failed"
        finally:
            state["running"] = False

    @router.get("")
    async def overview(request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        return _ok({"scope": _scope(), "running": state["running"], "error": state["error"], "last": store.last(), "runs": store.runs(),
                    "assets": store.assets()})

    @router.post("/run")
    async def run(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True, admin=True)
        if refused:
            return refused
        scope = _scope()
        if not scope["ok"]:
            return _err(scope["error"], "no usable audit scope", 409)
        with lock:
            if state["running"]:
                return _err("already_running", "an audit is running", 409)
            state["running"], state["error"] = True, ""
        threading.Thread(target=_worker, daemon=True, name="device-audit").start()
        await audit.record(request, session, "audit_run", "devices")
        return _ok({"started": True}, status=202)

    @router.post("/ticket")
    async def ticket(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        last = store.last()
        index = body.get("index")
        if last is None or not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(last["findings"]):
            return _err("no_such_finding", "that finding is not in the last report", 404)
        f = last["findings"][index]
        detail = f"Device Audit {last['at']}: {f['code']} at {f['subject']}. " + "; ".join(f"{k}={v}" for k, v in sorted(f["evidence"].items()))
        data = {"title": f"Audit: {f['code'].replace('_', ' ')} at {f['subject']}", "detail": detail[:2000], "priority": PRIORITY[f["level"]]}
        if f.get("device_id"):
            data["device_id"] = f["device_id"]
        try:
            made, created = await asyncio.to_thread(work.open_ticket, str(session.get("user_id")), data)
        except work_rules.WorkError as exc:
            if exc.code == "unknown_device":                       # a device that is only on the register: still a ticket, without the link
                data.pop("device_id", None)
                made, created = await asyncio.to_thread(work.open_ticket, str(session.get("user_id")), data)
            else:
                return _err(exc.code, f"work: {exc.code}", exc.status)
        await audit.record(request, session, "audit_ticket", str(made["ticket_id"]), code=f["code"])
        return _ok({"ticket_id": made["ticket_id"]}, status=201)

    return router
