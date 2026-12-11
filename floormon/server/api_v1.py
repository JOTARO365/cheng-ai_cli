"""floormon/server/api_v1.py — REST API v1 router (T-09c).

Routes:
  Live (always):
    GET  /api/v1/status       — device statuses from store
    GET  /api/v1/incidents    — open incidents from store

  Mock (FM_MOCK_API=1 only):
    GET/POST         /api/v1/users
    DELETE           /api/v1/users/{id}
    GET              /api/v1/departments
    GET              /api/v1/roles
    GET              /api/v1/devices
    GET              /api/v1/approvals
    POST             /api/v1/approvals/{id}/decision
    GET/POST         /api/v1/chat
    GET              /api/v1/workorders
    PATCH            /api/v1/workorders/{id}
    GET              /api/v1/tickets
    GET              /api/v1/filedoctor/reports
    GET              /api/v1/audit/diff
    GET              /api/v1/backups
    GET              /api/v1/certs
    GET              /api/v1/kb
    GET              /api/v1/alert-channels
    GET              /api/v1/llm-policy
    GET              /api/v1/connectors
    GET              /api/v1/auditlog

Envelope (all responses):
  Success: {"v":1, "source":"live"|"mock", "data":...}
  Error:   {"v":1, "error":{"code":"...","msg":"..."}} + matching HTTP status

Write routes (POST/PATCH/DELETE) validate the Origin header using the same
allowlist as the WebSocket endpoint (passed in at router creation time).
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Collection

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.mock_api import MockStore, get_mock_store, mock_enabled

log = logging.getLogger(__name__)

API_VERSION = 1


# ---------------------------------------------------------------------------
# Envelope helpers
# ---------------------------------------------------------------------------

def _ok(data: Any, source: str = "live", status: int = 200) -> JSONResponse:
    return JSONResponse({"v": API_VERSION, "source": source, "data": data},
                        status_code=status)


def _ok_mock(data: Any, status: int = 200) -> JSONResponse:
    return _ok(data, source="mock", status=status)


def _err(code: str, msg: str, status: int) -> JSONResponse:
    return JSONResponse({"v": API_VERSION, "error": {"code": code, "msg": msg}},
                        status_code=status)


_STATUS_CODES = {
    400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
    405: "method_not_allowed", 413: "too_large", 422: "invalid", 429: "rate_limited",
}


def install_error_envelope(app: Any) -> None:
    """Make every HTTP error of *app* use the v1 error envelope (FX-87).

    A route may raise HTTPException with detail={"code","msg"} to choose the code;
    otherwise the code follows the status.
    """

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _STATUS_CODES.get(
            exc.status_code, "server_error" if exc.status_code >= 500 else "error")
        msg = exc.detail
        if isinstance(msg, dict):
            code, msg = str(msg.get("code") or code), msg.get("msg") or code
        response = _err(code, str(msg), exc.status_code)
        response.headers.update(exc.headers or {})
        return response

    @app.exception_handler(RequestValidationError)
    async def _invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _err("invalid", "request validation failed", 422)


async def _read_object(request: Request, *strings: str) -> tuple[dict, JSONResponse | None]:
    """The JSON object body, or a 400 reply.  Fields in *strings* must be text."""
    try:
        body = await request.json()
    except Exception:
        return {}, _err("bad_request", "ต้องส่ง JSON", 400)
    if not isinstance(body, dict):
        return {}, _err("bad_request", "ต้องส่ง JSON object", 400)
    for name in strings:
        if body.get(name) is not None and not isinstance(body[name], str):
            return {}, _err("bad_request", f"ฟิลด์ {name} ต้องเป็นข้อความ", 400)
    return body, None


# Headers a reverse proxy / tunnel adds.  "X-CHENG-Proxy" mirrors app.py's
# _PROXY_MARKER_HEADER (not imported: circular import).
_FORWARDING_HEADERS = ("x-cheng-proxy", "x-forwarded-for", "forwarded", "x-real-ip",
                       "cf-connecting-ip", "cf-ray")
_LOOPBACK_HOSTNAMES = ("127.0.0.1", "localhost", "[::1]")


def _is_direct_local_browser(request: Request) -> bool:
    """True only for a browser on this machine talking to us directly.

    WHY all three checks: a tunnel (cloudflared) also connects from 127.0.0.1, so a
    loopback peer alone proves nothing.  Tunnels add forwarding headers and keep
    their public Host name; a direct local browser has neither.  No dev-mode bypass.
    """
    peer = (request.client.host if request.client else "") or ""
    if not (peer.startswith("127.") or peer == "::1"):
        return False
    if any(request.headers.get(h) for h in _FORWARDING_HEADERS):
        return False
    host = request.headers.get("host", "").lower()
    hostname = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
    return hostname in _LOOPBACK_HOSTNAMES


def _not_implemented() -> JSONResponse:
    return _err("not_implemented", "ยังไม่มี backend — ต้องตั้ง FM_MOCK_API=1", 404)


# ---------------------------------------------------------------------------
# Origin check for write routes
# ---------------------------------------------------------------------------

def _check_write_origin(request: Request, allowed_origins: frozenset[str]) -> None:
    """Raise 403 if the write request Origin is not in the allowed set.

    WHY: mock write routes mutate shared state; a cross-origin request could
    trigger state changes via CSRF.  Read routes are read-only so we don't
    block them here (the WS channel guards actual actuation).
    """
    origin = request.headers.get("origin") or request.headers.get("Origin")
    if not is_origin_allowed(origin, allowed_origins):
        raise HTTPException(status_code=403, detail="Origin not allowed for write routes")


# ---------------------------------------------------------------------------
# Router factory
# ---------------------------------------------------------------------------

def create_router(
    *,
    store: Any = None,
    mock_store: MockStore | None = None,
    allowed_origins: frozenset[str] = frozenset(),
    verifier: Any = None,
) -> APIRouter:
    """Create and return the /api/v1 router.

    Args:
        store:           PgStore-compatible object (live data source).
        mock_store:      MockStore; defaults to the module-level instance.
        allowed_origins: Allowed Origin values for write routes.
        verifier:        SessionVerifier for mock writes (the one the WebSocket
                         uses); defaults to the module-level verifier.
    """
    router = APIRouter(prefix="/api/v1")
    _mstore = mock_store or get_mock_store()

    # ── Live routes ─────────────────────────────────────────────────────────

    @router.get("/status")
    async def get_status() -> JSONResponse:
        """Current device statuses from the store."""
        statuses: list[dict] = []
        if store is not None and hasattr(store, "list_device_statuses"):
            try:
                for ds in store.list_device_statuses():
                    statuses.append({
                        "device_id": ds.device_id,
                        "status": ds.status,
                        "since": (ds.since.isoformat()
                                  if hasattr(ds.since, "isoformat") else str(ds.since)),
                    })
            except Exception as exc:
                log.warning("api/v1/status: store query failed: %s", exc)
                return _err("store_error", "ไม่สามารถอ่านสถานะจาก store", 500)
        return _ok({"statuses": statuses})

    @router.get("/teamchat")
    async def get_teamchat() -> JSONResponse:
        """Port of the WebSocket-IRC gateway (a separate process on this host)."""
        try:
            port = int(os.getenv("FM_GW_PORT", "8766"))
        except ValueError:
            port = 8766
        return _ok({"port": port})

    @router.get("/incidents")
    async def get_incidents() -> JSONResponse:
        """Active incidents (open or acknowledged) from the store."""
        incidents: list[dict] = []
        if store is not None and hasattr(store, "list_incidents"):
            try:
                active = [i for state in ("open", "acknowledged")
                          for i in store.list_incidents(status=state)]
                for inc in active:
                    incidents.append({
                        "incident_id": str(inc.incident_id),
                        "root_device": inc.root_device_id,
                        "affected": inc.affected,
                        "status": inc.status,
                        "summary": inc.summary,
                        "opened_at": (
                            inc.opened_at.isoformat()
                            if inc.opened_at and hasattr(inc.opened_at, "isoformat")
                            else str(inc.opened_at or "")
                        ),
                        "acknowledged_at": (
                            inc.acknowledged_at.isoformat()
                            if getattr(inc, "acknowledged_at", None) else ""
                        ),
                    })
            except Exception as exc:
                log.warning("api/v1/incidents: store query failed: %s", exc)
                return _err("store_error", "ไม่สามารถอ่านเหตุการณ์จาก store", 500)
        return _ok({"incidents": incidents})

    # ── Mock routes (guarded by mock_enabled()) ───────────────────────────

    def _guard_mock() -> None:
        """Return 404 not_implemented when mock is disabled."""
        if not mock_enabled():
            raise HTTPException(status_code=404,
                                detail={"code": "not_implemented",
                                        "msg": "ยังไม่มี backend — ต้องตั้ง FM_MOCK_API=1"})

    def _guard_mock_local(request: Request) -> None:
        """Guard mock route: 404 if disabled, 403 if request is not local/gate-approved.

        WHY locality check on reads too: a tunnelled GET leaks internal data
        (users, devices, certs) to anyone on the internet who guesses the URL.
        Gate-approved requests (FM_TUNNEL_TOKEN + cookie) are allowed for reads;
        the gate itself blocks writes before this guard is reached.
        """
        _guard_mock()
        from floormon.server.locality import is_local_or_gate_ok
        if not is_local_or_gate_ok(request):
            raise HTTPException(status_code=403, detail="Tunnel/proxy request refused for mock route")

    def _guard_mock_write(request: Request) -> None:
        """Every mock write: enabled + local, a session, then an allowed Origin."""
        _guard_mock_local(request)
        from floormon.server import auth
        if (verifier or auth._CURRENT_VERIFIER).verify(request) is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        _check_write_origin(request, allowed_origins)

    @router.get("/users")
    async def list_users(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"users": _mstore.list_users()})

    @router.post("/users", status_code=201)
    async def add_user(request: Request) -> JSONResponse:
        _guard_mock_write(request)
        body, bad = await _read_object(request)
        if bad:
            return bad
        name = body.get("name", "")
        email = body.get("email", "")
        dept = body.get("dept", "")
        role = body.get("role", "")
        if not (name and email and dept and role):
            return _err("bad_request", "ต้องมีฟิลด์ name, email, dept, role", 400)
        user = _mstore.add_user(name=str(name), email=str(email),
                                dept=str(dept), role=str(role))
        return _ok_mock({"user": user}, status=201)

    @router.delete("/users/{uid}")
    async def delete_user(uid: str, request: Request) -> JSONResponse:
        _guard_mock_write(request)
        if not _mstore.delete_user(uid):
            return _err("not_found", f"ไม่พบผู้ใช้ {uid}", 404)
        return _ok_mock({"deleted": True})

    @router.get("/departments")
    async def list_departments(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"departments": _mstore.list_departments()})

    @router.get("/roles")
    async def list_roles(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"roles": _mstore.list_roles()})

    @router.get("/devices")
    async def list_devices(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"devices": _mstore.list_devices()})

    @router.get("/approvals")
    async def list_approvals(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"approvals": _mstore.list_approvals()})

    @router.post("/approvals/{appr_id}/decision")
    async def record_decision(appr_id: str, request: Request) -> JSONResponse:
        """Record an approval decision. NEVER triggers any real action."""
        _guard_mock_write(request)
        body, bad = await _read_object(request)
        if bad:
            return bad
        decision = body.get("decision", "")
        if decision not in ("approved", "rejected"):
            return _err("bad_request", "decision ต้องเป็น 'approved' หรือ 'rejected'", 400)
        found = _mstore.record_decision(appr_id, decision)
        if not found:
            return _err("not_found", f"ไม่พบคำขออนุมัติ {appr_id}", 404)
        return _ok_mock({"recorded": True, "decision": decision})

    @router.get("/chat")
    async def list_chat(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"messages": _mstore.list_chat()})

    @router.post("/chat", status_code=201)
    async def send_chat(request: Request) -> JSONResponse:
        _guard_mock_write(request)
        body, bad = await _read_object(request)
        if bad:
            return bad
        text = body.get("text", "")
        if not text:
            return _err("bad_request", "ต้องมีฟิลด์ text", 400)
        reply = _mstore.add_chat(str(text))
        return _ok_mock({"reply": reply}, status=201)

    @router.get("/workorders")
    async def list_workorders(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"workorders": _mstore.list_workorders()})

    @router.patch("/workorders/{wo_id}")
    async def update_workorder(wo_id: str, request: Request) -> JSONResponse:
        _guard_mock_write(request)
        body, bad = await _read_object(request)
        if bad:
            return bad
        status_val = body.get("status", "")
        if not status_val:
            return _err("bad_request", "ต้องมีฟิลด์ status", 400)
        found = _mstore.update_workorder(wo_id, str(status_val))
        if not found:
            return _err("not_found", f"ไม่พบใบงาน {wo_id}", 404)
        return _ok_mock({"updated": True})

    @router.get("/tickets")
    async def list_tickets(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"tickets": _mstore.list_tickets()})

    @router.get("/filedoctor/reports")
    async def list_filedoctor(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"reports": _mstore.list_filedoctor_reports()})

    @router.get("/audit/diff")
    async def list_audit_diff(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"diff": _mstore.list_audit_diff()})

    @router.get("/backups")
    async def list_backups(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"beats": _mstore.list_backups()})

    @router.get("/certs")
    async def list_certs(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"certs": _mstore.list_certs()})

    @router.get("/kb")
    async def list_kb(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"articles": _mstore.list_kb()})

    @router.get("/alert-channels")
    async def list_alert_channels(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"channels": _mstore.list_alert_channels()})

    @router.get("/llm-policy")
    async def get_llm_policy(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"policy": _mstore.get_llm_policy()})

    @router.get("/connectors")
    async def list_connectors(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"connectors": _mstore.list_connectors()})

    @router.get("/auditlog")
    async def list_auditlog(request: Request) -> JSONResponse:
        _guard_mock_local(request)
        return _ok_mock({"entries": _mstore.list_auditlog()})

    # ── AI provider management routes ─────────────────────────────────────────
    # These are live routes (not mock-gated) that require it_admin role.
    # They manage the active LLM provider and store API keys outside the repo.

    def _require_it_admin(request: Request) -> dict | None:
        """Return session dict if the caller is it_admin; raise 403 otherwise.

        Accepts the stub verifier when FM_DEV_STUB_AUTH=1 on loopback
        (the stub returns role='admin' which satisfies it_admin).
        """
        from floormon.server.auth import _CURRENT_VERIFIER
        session = _CURRENT_VERIFIER.verify(request)
        if session is None:
            raise HTTPException(status_code=403, detail="Authentication required")
        role = session.get("role", "")
        if role not in ("admin", "owner", "it_admin"):
            raise HTTPException(status_code=403, detail="it_admin role required")
        return session

    def _require_owner(session: dict) -> None:
        """Subscription sign-ins are the owner's personal trial, nobody else's."""
        if session.get("role") not in ("admin", "owner"):
            raise HTTPException(status_code=403,
                                detail={"code": "owner_only", "msg": "owner only"})

    def _guard_it_admin_local(request: Request) -> None:
        """Locality guard for it_admin routes in stub/dev mode (FX-83).

        Call BEFORE _require_it_admin() on every it_admin route that is not
        already guarded by its own _is_direct_local_browser check (the SIWC
        route has one; all others must call this).

        WHY not in _StubVerifier.verify(): the SIWC test injects _StubVerifier
        and expects auth to PASS so the route-level "local_only" error surfaces.
        Adding locality to the verifier would change the error code the SIWC tests
        observe.  Route-level guards keep each call site explicit.
        """
        from floormon.server.auth import dev_stub_enabled
        from floormon.server.locality import is_local_or_gate_ok
        if dev_stub_enabled() and not is_local_or_gate_ok(request):
            raise HTTPException(status_code=403, detail="Tunnel/proxy request refused (stub mode)")

    @router.get("/ai/status")
    async def get_ai_status() -> JSONResponse:
        """Public: active provider id + connection state (no credentials)."""
        from floormon.server.ai_config import get_active_provider_id, PROVIDER_IDS
        from floormon.server.ai_status_cache import get_cached_status

        provider_id = get_active_provider_id()
        if provider_id is None:
            return _ok({"provider": None, "state": "unavailable"})

        # A refresh calls the provider: keep it off the event loop.
        cached = await asyncio.to_thread(get_cached_status, provider_id)
        return _ok({"provider": provider_id, "state": cached.get("state", "unavailable")})

    def _ai_admin(request: Request, *, write: bool) -> dict:
        _guard_it_admin_local(request)
        session = _require_it_admin(request)
        if write:
            _check_write_origin(request, allowed_origins)
        return session

    def _ai_refused(exc: Any) -> JSONResponse:
        return _err(exc.code, f"AI settings: {exc.code}", exc.status)

    @router.get("/ai/providers")
    async def list_ai_providers(request: Request) -> JSONResponse:
        """it_admin only: providers with their settings (never a key)."""
        session = _ai_admin(request, write=False)
        from floormon.ai import service as ai_service
        return _ok({"providers": await asyncio.to_thread(ai_service.describe, session["role"])})

    @router.post("/ai/provider")
    async def set_ai_provider(request: Request) -> JSONResponse:
        """it_admin only: save a key, model or local address, and (by default) activate.

        {id, api_key?, base_url?, model?, effort?, activate?}.  The key is never logged or returned.
        """
        session = _ai_admin(request, write=True)
        body, bad = await _read_object(request, "id", "api_key", "base_url", "model", "effort")
        if bad:
            return bad
        from floormon.ai import service as ai_service
        try:
            done = await asyncio.to_thread(
                ai_service.save, session["role"], body.get("id", ""),
                api_key=body.get("api_key") or "", url=body.get("base_url") or "",
                model=body.get("model") or "", effort=body.get("effort") or "", activate=body.get("activate", True) is True)
        except ai_service.AIError as exc:
            return _ai_refused(exc)
        await audit.record(request, session, "ai_provider_set", done["set"],
                           has_key=done["has_key"], model=done["model"],
                           activated=done["activated"])
        return _ok(done)

    @router.post("/ai/provider/remove")
    async def remove_ai_provider(request: Request) -> JSONResponse:
        """it_admin only: forget a provider's key (or sign-in) and deactivate it."""
        session = _ai_admin(request, write=True)
        body, bad = await _read_object(request, "id")
        if bad:
            return bad
        from floormon.ai import service as ai_service
        try:
            await asyncio.to_thread(ai_service.remove_key, session["role"], body.get("id", ""))
        except ai_service.AIError as exc:
            return _ai_refused(exc)
        await audit.record(request, session, "ai_provider_remove", body.get("id", ""))
        return _ok({"removed": body.get("id", "")})

    @router.post("/ai/provider/test")
    async def test_ai_provider(request: Request) -> JSONResponse:
        """it_admin only: test connectivity/auth for a provider. Returns latency_ms."""
        session = _ai_admin(request, write=True)
        body, bad = await _read_object(request, "id")
        if bad:
            return bad
        provider_id = body.get("id", "")

        from floormon.ai import service as ai_service
        from floormon.server.ai_config import PROVIDER_IDS
        if provider_id not in PROVIDER_IDS:
            return _err("bad_request", f"unknown provider id: {provider_id}", 400)
        try:
            ai_service.check(session["role"], ai_service.spec_of(provider_id))
        except ai_service.AIError as exc:
            return _ai_refused(exc)

        import time
        t0 = time.monotonic()
        ok, error_code, extra = await asyncio.to_thread(_test_provider, provider_id)
        latency_ms = int((time.monotonic() - t0) * 1000)
        await audit.record(request, session, "ai_provider_test", provider_id,
                           result=error_code or "ok")

        return _ok({
            "ok": ok,
            "latency_ms": latency_ms,
            "error_code": error_code,
            **extra,
        })

    asking = asyncio.Lock()

    @router.post("/ai/ask")
    async def ask_ai(request: Request) -> JSONResponse:
        """it_admin only: one question to the active (or the given) provider."""
        session = _ai_admin(request, write=True)
        body, bad = await _read_object(request, "id", "prompt")
        if bad:
            return bad
        from floormon.ai import service as ai_service
        if asking.locked():                    # each question may cost money
            return _err("busy", "another question is still running", 429)
        async with asking:
            try:
                answer = await asyncio.to_thread(
                    ai_service.ask, session["role"], body.get("prompt") or "",
                    body.get("id") or None)
            except ai_service.AIError as exc:
                await audit.record(request, session, "ai_ask", str(body.get("id") or ""),
                                   result=exc.code)
                return _ai_refused(exc)
        await audit.record(request, session, "ai_ask", answer["provider"],
                           model=answer["model"], result="ok")
        return _ok(answer)

    @router.post("/ai/claude/login/start")
    async def claude_login_start(request: Request) -> JSONResponse:
        """it_admin only: start the Claude CLI OAuth flow; returns the browser URL.

        UNVERIFIED — Claude CLI not installed in WSL yet.
        """
        _require_owner(_ai_admin(request, write=True))
        log.info("AUDIT claude_login_start requested")
        await audit.record(request, _require_it_admin(request), "claude_login_start")
        # Import here to avoid circular imports at module load time
        from floormon.lanes.runner import LaneRunner, LaneError

        def _audit_cb(job_id: object, template_id: str, ok: bool, code: str) -> None:
            log.info(
                "AUDIT claude_login_start lane job_id=%s template=%s ok=%s code=%s",
                job_id, template_id, ok, code,
            )

        runner = LaneRunner(audit_callback=_audit_cb)
        try:
            jid = await runner.submit("claude.login_start", kind="login_start")
            lr = await runner.result(jid)
        except LaneError as exc:
            return _err("not_installed", f"Lane error: {exc}", 503)
        if not lr.ok:
            return _err(lr.error_code or "error", lr.error_detail, 503)
        # Login start returns a URL to open in the browser
        return _ok({"url": lr.result_text})

    @router.post("/ai/claude/login/finish")
    async def claude_login_finish(request: Request) -> JSONResponse:
        """it_admin only: complete the Claude CLI OAuth flow with the pasted code.

        UNVERIFIED — Claude CLI not installed in WSL yet.
        """
        _require_owner(_ai_admin(request, write=True))
        body, bad = await _read_object(request, "code")
        if bad:
            return bad
        code = body.get("code", "")
        if not code:
            return _err("bad_request", "ต้องมีฟิลด์ code", 400)

        log.info("AUDIT claude_login_finish requested (code not logged)")
        await audit.record(request, _require_it_admin(request), "claude_login_finish")
        from floormon.lanes.runner import LaneRunner, LaneError

        def _audit_cb(job_id: object, template_id: str, ok: bool, code: str) -> None:
            log.info(
                "AUDIT claude_login_finish lane job_id=%s template=%s ok=%s code=%s",
                job_id, template_id, ok, code,
            )

        runner = LaneRunner(audit_callback=_audit_cb)
        try:
            jid = await runner.submit(
                "claude.login_finish",
                prompt=code,  # code passed via file, never argv
                kind="login_finish",
            )
            lr = await runner.result(jid)
        except LaneError as exc:
            return _err("not_installed", f"Lane error: {exc}", 503)
        if not lr.ok:
            return _err(lr.error_code or "error", lr.error_detail, 503)
        return _ok({"logged_in": True})

    # ── SIWC: GET /ai/chatgpt/login/start ──────────────────────────────────────
    @router.get("/ai/chatgpt/login/start")
    async def chatgpt_login_start(request: Request) -> JSONResponse:
        """it_admin only, loopback-only: start Sign in with ChatGPT OAuth flow.

        Returns the authorization URL for the caller to open in a browser.
        Refused with error code 'local_only' if request is not from loopback.
        WHY loopback restriction: callback URI is http://127.0.0.1:<port>/auth/callback;
        the OAuth server will redirect there, so this route must only be called
        from the same machine.
        """
        _require_owner(_require_it_admin(request))

        if not _is_direct_local_browser(request):
            return _err("local_only", "SIWC login must be initiated from the local machine", 403)

        # Determine the port the server is listening on
        server_port = int(os.getenv("FM_SERVER_PORT", "8765"))
        redirect_uri = f"http://127.0.0.1:{server_port}/auth/callback"

        from floormon.server.siwc import build_authorize_url, SIWCError
        try:
            url, _pending = build_authorize_url(redirect_uri)
        except SIWCError as exc:
            return _err(exc.code, exc.detail, 500)

        log.info("AUDIT chatgpt_login_start: authorize URL built (state not logged)")
        return _ok({"authorize_url": url, "redirect_uri": redirect_uri})

    return router


# ---------------------------------------------------------------------------
# Helpers (module-level, shared by router factory)
# ---------------------------------------------------------------------------

def _is_safe_base_url(url: str) -> bool:
    """Return True if url points to a loopback or RFC-1918 private address.

    WHY: ollama should only be used locally; allowing arbitrary base_url would
    let an it_admin proxy requests through the server to external hosts (SSRF).

    FX-85 fix: use urllib.parse + ipaddress to detect SSRF bypass patterns such
    as http://127.0.0.1:80@evil.example/ where the @ makes the browser treat
    "evil.example" as the host. The old regex matched the IP prefix before the @
    and failed to notice the real host after it.
    """
    import ipaddress
    import urllib.parse

    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return False

    # Reject schemes other than http/https
    if parsed.scheme not in ("http", "https"):
        return False

    # Reject any URL that has userinfo (user:pass@ or user@) — these are
    # ambiguous and used in SSRF bypass: http://127.0.0.1@evil.com/
    if parsed.username is not None or parsed.password is not None:
        return False

    hostname = parsed.hostname
    if not hostname:
        return False

    # Accept "localhost" by name
    if hostname.lower() == "localhost":
        return True

    # For everything else, parse as an IP address and check ranges
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        return False  # not an IP address → reject

    if ip.is_loopback:                          # (::1 also counts as "reserved")
        return True
    # 169.254.x.x (cloud metadata), 0.0.0.0 and multicast count as "private" but are
    # not a server of ours.
    if ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        return False
    return ip.is_private


def _test_provider(provider_id: str) -> tuple[bool, str, dict]:
    """Check a provider.  Returns (ok, error_code, extra); extra may hold "models"."""
    from floormon.ai import service as ai_service
    try:
        if provider_id == "claude_cli":
            from ai.providers.claude_cli import ClaudeCliProvider
            detail = ClaudeCliProvider().health_detail()
            ok = detail["state"] == "connected"
            return ok, ("" if ok else detail["state"]), {}

        if provider_id == "codex_cli":
            from floormon.ai import codex_cli
            state = codex_cli.state()                       # asks nothing of the model
            if state != "connected":
                return False, state, {}
            names, efforts = codex_cli.models()
            return True, "", ({"models": ["default", *names], "efforts": efforts} if names else {})

        if provider_id == "agy_cli":
            from floormon.ai import agy_cli
            state, models = agy_cli.status()                # asks nothing of the model
            ok = state == "connected"
            return ok, ("" if ok else state), ({"models": models} if ok else {})

        if provider_id == "chatgpt_siwc":
            # A usable (or refreshable) token; sending questions this way is unverified.
            from floormon.server.siwc import SIWCError, get_access_token
            try:
                get_access_token()
            except SIWCError as exc:
                return False, exc.code, {}
            return True, "", {}

        return ai_service.test(provider_id)
    except Exception as exc:  # noqa: BLE001 - never leak details
        log.warning("test_provider[%s] error: %s", provider_id, type(exc).__name__)
        return False, "error", {}
