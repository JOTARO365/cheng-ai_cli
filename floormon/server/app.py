"""floormon/server/app.py — FastAPI application factory (T-07).

Responsibilities:
  - WebSocket hub (protocol v1, AF §5.5): accept connections, send snapshot + events.
  - Static viewer serving (viewer/ directory).
  - Floor file serving (GET /floors/<id>.cub and /floors/<id>.floor.json):
    allowlisted floor ids only; validate_floor MUST pass before serving (Gate B).
    No directory listing; traversal rejected.
  - POST /ingest/events (AF §5.25 ฎ).
  - Security headers (CSP — D19).
  - Proxy marker handling (A-73): trust X-CHENG-Proxy marker; treat proxied requests
    as untrusted/remote; strip client-forged markers.

Factory pattern (create_app) so tests can inject fakes for store, bus, floor_data,
verifier without touching module-level globals.

WHY bind 127.0.0.1 only: external access is through the reverse proxy only
(AF §5.15 item 4), never directly from the LAN to this process.
"""
from __future__ import annotations

import hashlib
import asyncio
import json
import time
import logging
import os
from pathlib import Path
from typing import Callable, Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse

from floormon.bus import Bus
from floormon.origin import build_allowed_origins, check_ws_origin
from floormon.server.auth import SessionVerifier, _CURRENT_VERIFIER, inject_verifier
from floormon.accounts.service import IT_ROLES
from floormon.server.ingest import ALLOWED_EVENT_KINDS, IngestGate

# ── Floor allowlist (server-side) ─────────────────────────────────────────────
# Maps allowed floor IDs → (cub suffix, json suffix).
# Only floor IDs present here may be served.  New floors must be added explicitly.
# WHY server-side allowlist: viewer sends arbitrary ?floor= param; we must never
# serve arbitrary filesystem paths — only the files whose floor validates.
_FLOOR_ALLOWLIST: frozenset[str] = frozenset({"office1"})

log = logging.getLogger(__name__)

# "admin" is the development stub's role.
_IT_ROLES = IT_ROLES | {"admin"}
WS_RECHECK_SEC = 30.0

PROTOCOL_VERSION = 1

# Proxy marker header name (A-73).
_PROXY_MARKER_HEADER = "X-CHENG-Proxy"

# Default CSP (D19): no inline scripts, no external resources.
_CSP_VALUE = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self' ws: wss:; "
    "frame-ancestors 'none';"
)


# ── middleware ────────────────────────────────────────────────────────────────

class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add CSP and other security headers to every response (D19)."""

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = _CSP_VALUE
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        # Without this a browser may keep an old script next to a new page
        # (heuristic caching).  "no-cache" still stores files but asks first.
        if request.url.path.startswith(("/viewer", "/floors")):
            response.headers["Cache-Control"] = "no-cache"
        return response


class ProxyMarkerMiddleware(BaseHTTPMiddleware):
    """Handle proxy marker (A-73).

    - Strip X-CHENG-Proxy header added by the client (not by our proxy).
    - Set request.state.is_proxied = True when the header arrives from the proxy.
    - Requests arriving via proxy are UNTRUSTED/REMOTE even if they come from
      127.0.0.1 (the proxy is on localhost).

    WHY strip client-forged markers: a client on localhost could add this header
    to bypass IP-based trust.  We strip it then re-add it only from the proxy layer.
    The app never re-adds it — the proxy does.
    """

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        # Mark whether this request came through the proxy.
        request.state.is_proxied = _PROXY_MARKER_HEADER in request.headers
        # We cannot mutate request.headers directly in Starlette — record it in state
        # and downstream code reads request.state.is_proxied, not the raw header.
        response = await call_next(request)
        # Ensure the marker is never forwarded to the client.
        if _PROXY_MARKER_HEADER in response.headers:
            del response.headers[_PROXY_MARKER_HEADER]
        return response


# ── WS connection state ───────────────────────────────────────────────────────

class _WSClient:
    """State for one WebSocket connection."""

    def __init__(self, ws: WebSocket, session: dict, floor_id: str) -> None:
        self.ws = ws
        self.session = session
        self.floor_id = floor_id


# ── app factory ──────────────────────────────────────────────────────────────

def create_app(
    *,
    store: Any = None,
    bus: Bus | None = None,
    floor_data: dict | None = None,
    verifier: SessionVerifier | None = None,
    ingest_keys: dict[str, bytes] | None = None,
    viewer_dir: str | Path | None = None,
    floors_dir: str | Path | None = None,
    floor_allowlist: frozenset[str] | None = None,
    building_allowlist: frozenset[str] | None = None,
    public_base_url: str = "http://127.0.0.1:8765",
    allowed_origins: frozenset[str] | None = None,
    user_floors: Any = None,
    floor_vision: Any = None,
    monitoring: bool = False,
    irc_configured: bool = False,
    accounts: Any = None,
    google: Any = None,
    lan_url: "str | Callable[[], str]" = "",
    address_book: "str | os.PathLike | None" = None,
    watch_file: "str | os.PathLike | None" = None,
    knowledge_file: "str | os.PathLike | None" = None,
    files_dir: "str | os.PathLike | None" = None,
    auto_file: "str | os.PathLike | None" = None,
    profile_file: "str | os.PathLike | None" = None,
    attachments_dir: "str | os.PathLike | None" = None,
    insight_file: "str | os.PathLike | None" = None,
    ransom_dir: "str | os.PathLike | None" = None,
    setup_dir: "str | os.PathLike | None" = None,
    assets_file: "str | os.PathLike | None" = None,
    board_file: "str | os.PathLike | None" = None,
    moves_file: "str | os.PathLike | None" = None,
) -> FastAPI:
    """Create and configure the FastAPI app.

    Args:
        store:           PgStore-compatible object (may be None in unit tests).
        bus:             Bus instance; a new Bus() is created if not provided.
        floor_data:      Parsed + validated floor.json dict.
        verifier:        SessionVerifier; falls back to module-level _CURRENT_VERIFIER.
        ingest_keys:     {key_id: secret_bytes} for HMAC validation.
        viewer_dir:      Path to the static viewer directory.
        floors_dir:      Path to the floors directory (served at /floors/).
                         If None, defaults to <viewer_dir>/../floors/ when viewer_dir
                         is set, otherwise floor serving is disabled.
        floor_allowlist: Explicit set of allowed floor IDs.  Defaults to
                         _FLOOR_ALLOWLIST.  Pass frozenset() to disable floor serving.
        public_base_url: Used for cookie scope, CORS, redirects (A-73 §config).
        allowed_origins: Explicit set of allowed WS Origin values.  When None,
                         built from public_base_url + FM_ALLOWED_ORIGINS env.
                         Fail-closed: missing/null/unknown origin → 1008.
    """
    _bus = bus or Bus()
    _verifier = verifier or _CURRENT_VERIFIER
    if accounts is not None:
        # Password sign-in replaces every other way of saying who someone is.
        from floormon.server.auth_api import CookieVerifier
        _verifier = CookieVerifier(accounts)
        inject_verifier(_verifier)
    _floor = floor_data or {}
    _gate = IngestGate(ingest_keys or {})
    _floor_allowlist: frozenset[str] = (
        floor_allowlist if floor_allowlist is not None else _FLOOR_ALLOWLIST
    )
    _building_allowlist: frozenset[str] = (
        building_allowlist if building_allowlist is not None else frozenset()
    )

    # Resolve floors directory.
    _floors_dir: Path | None = None
    if floors_dir:
        fp = Path(floors_dir)
        if fp.exists():
            _floors_dir = fp
    elif viewer_dir:
        fp2 = Path(viewer_dir).parent / "floors"
        if fp2.exists():
            _floors_dir = fp2

    # WHY build from public_base_url: the browser Origin on a loopback page is
    # the scheme+host+port where the page was served.  public_base_url records
    # exactly that.  FM_ALLOWED_ORIGINS adds reverse-proxy / staging URLs.
    _allowed_origins: frozenset[str] = (
        allowed_origins
        if allowed_origins is not None
        else build_allowed_origins(public_base_url=public_base_url)
    )

    app = FastAPI(title="VISSANIX", version="0.1.0")

    # ── middleware ─────────────────────────────────────────────────────────
    if accounts is not None:
        from floormon.server.auth_api import AuthGate
        app.add_middleware(AuthGate, verifier=_verifier)    # added first = innermost
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(ProxyMarkerMiddleware)

    # ── static viewer (optional — viewer_dir may not exist in pure API tests) ─
    if viewer_dir:
        vp = Path(viewer_dir)
        if vp.exists():
            app.mount("/viewer", StaticFiles(directory=str(vp), html=True), name="viewer")

    def _serve_building_path(path: str) -> FileResponse:
        """Serve building.json or one of its floors; only allowlisted buildings,
        only files that building.json lists, only after Python validation passes."""
        parts = path.split("/")
        if len(parts) != 2 or ".." in path or "\\" in path or not _floors_dir:
            raise HTTPException(status_code=403, detail="traversal not allowed")
        building_id, name = parts
        if building_id not in _building_allowlist:
            raise HTTPException(status_code=403, detail="building not in allowlist")
        bdir = _floors_dir / building_id
        bpath = bdir / "building.json"
        if not bpath.is_file():
            raise HTTPException(status_code=404, detail="building not found")
        from floormon.floors.validator import validate_building, validate_floor
        try:
            bres = validate_building(bpath)
        except Exception as exc:  # validator must not raise; fail closed if it does
            raise HTTPException(status_code=500, detail="building validation error") from exc
        if not bres.ok:
            raise HTTPException(status_code=403, detail="building validation failed")
        if name == "building.json":
            return FileResponse(str(bpath), media_type="application/json")
        listed = {f.get("floor") for f in json.loads(bpath.read_text(encoding="utf-8")).get("floors", [])
                  if isinstance(f, dict)}
        stem = name[: -len(".floor.json")] if name.endswith(".floor.json") else (
            name[: -len(".cub")] if name.endswith(".cub") else None)
        if not stem or f"{stem}.floor.json" not in listed:
            raise HTTPException(status_code=403, detail="floor not listed in building")
        cub, fjson = bdir / f"{stem}.cub", bdir / f"{stem}.floor.json"
        if not (cub.is_file() and fjson.is_file()) or not validate_floor(cub, fjson).ok:
            raise HTTPException(status_code=403, detail="floor validation failed")
        if name.endswith(".cub"):
            return FileResponse(str(cub), media_type="text/plain; charset=utf-8")
        return FileResponse(str(fjson), media_type="application/json")

    # ── floor file serving (GET /floors/<floor_id>.cub|.floor.json) ───────
    # Serves floor files ONLY after validate_floor passes (Gate B requirement).
    # Allowlist enforced; traversal rejected (no path separators or '..').
    if _floors_dir and _floor_allowlist:

        @app.get("/floors/{filename:path}")
        async def serve_floor_file(filename: str) -> FileResponse:
            """Serve a floor file (.cub or .floor.json) after validation.

            Allowed patterns: <floor_id>.cub  |  <floor_id>.floor.json
            Only floor IDs in floor_allowlist are served.
            validate_floor must return ok=True; otherwise 403.
            Traversal (any '..', '/', '\') is rejected with 403.
            """
            # WHY here: this catch-all route is registered first, so building paths
            # ("<building>/building.json", "<building>/<floor>.cub|.floor.json")
            # must be handled here or they never reach a more specific route.
            if "/" in filename:
                return _serve_building_path(filename)

            # Reject traversal: path separators and parent-dir markers are forbidden.
            # 'filename' is already the raw URL segment; Starlette preserves it.
            if ".." in filename or "\\" in filename:
                raise HTTPException(status_code=403, detail="traversal not allowed")

            # Extract floor_id and ext.
            floor_id: str | None = None
            if filename.endswith(".floor.json"):
                floor_id = filename[: -len(".floor.json")]
            elif filename.endswith(".cub"):
                floor_id = filename[: -len(".cub")]

            if not floor_id or floor_id not in _floor_allowlist:
                raise HTTPException(status_code=403, detail="floor not in allowlist")

            # Double-check: floor_id must not contain path separators after stripping.
            if "/" in floor_id or "\\" in floor_id or ".." in floor_id:
                raise HTTPException(status_code=403, detail="traversal not allowed")

            cub_path = _floors_dir / f"{floor_id}.cub"
            json_path = _floors_dir / f"{floor_id}.floor.json"

            if not cub_path.exists() or not json_path.exists():
                raise HTTPException(status_code=404, detail="floor files not found")

            # Validate the whole floor before serving any part of it.
            # WHY validate both when serving one: a partial floor (e.g. a valid
            # .cub but invalid .floor.json) must not be reachable at all.
            try:
                from floormon.floors.validator import validate_floor
                result = validate_floor(cub_path, json_path)
                if not result.ok:
                    log.warning(
                        "serve_floor_file: validation failed for %r: %s",
                        floor_id,
                        result.errors,
                    )
                    raise HTTPException(
                        status_code=403,
                        detail=f"floor validation failed: {'; '.join(result.errors)}",
                    )
            except HTTPException:
                raise
            except Exception as exc:
                log.warning("serve_floor_file: validate_floor error for %r: %s", floor_id, exc)
                raise HTTPException(status_code=500, detail="floor validation error") from exc

            # Serve the requested file.
            target = cub_path if filename.endswith(".cub") else json_path
            media_type = (
                "text/plain; charset=utf-8"
                if filename.endswith(".cub")
                else "application/json"
            )
            return FileResponse(str(target), media_type=media_type)

    # ── Building file serving (GET /floors/<building_id>/building.json) ───
    # Serves building.json only after validate_building passes.
    # Building ID must be in building_allowlist; traversal rejected.
    if _floors_dir and _building_allowlist:

        @app.get("/floors/{building_id}/building.json")
        async def serve_building_json(building_id: str) -> FileResponse:
            """Serve a building's building.json after validate_building passes.

            WHY separate from floor serving: buildings live in sub-directories
            (floors/rpd/building.json) while floor files are flat.  The existing
            floor handler rejects paths containing '/' — this handler handles
            the sub-directory case explicitly.
            """
            # Reject traversal.
            if ".." in building_id or "/" in building_id or "\\" in building_id:
                raise HTTPException(status_code=403, detail="traversal not allowed")
            if not building_id or building_id not in _building_allowlist:
                raise HTTPException(status_code=403, detail="building not in allowlist")

            building_path = _floors_dir / building_id / "building.json"
            if not building_path.exists():
                raise HTTPException(status_code=404, detail="building not found")

            try:
                from floormon.floors.validator import validate_building
                result = validate_building(building_path)
                if not result.ok:
                    log.warning(
                        "serve_building_json: validation failed for %r: %s",
                        building_id,
                        result.errors,
                    )
                    raise HTTPException(
                        status_code=403,
                        detail=f"building validation failed: {'; '.join(result.errors)}",
                    )
            except HTTPException:
                raise
            except Exception as exc:
                log.warning("serve_building_json: error for %r: %s", building_id, exc)
                raise HTTPException(status_code=500, detail="building validation error") from exc

            return FileResponse(str(building_path), media_type="application/json")

    # ── WebSocket hub ──────────────────────────────────────────────────────

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        # ── Origin / CSRF check (AF §5.5, §2.1) ───────────────────────────
        # Must happen BEFORE accept() so a rejected connection is closed at
        # the HTTP upgrade level (close code 1008, policy violation).
        # Starlette normalises header names to lowercase.
        origin = ws.headers.get("origin")
        if not check_ws_origin(origin, _allowed_origins, context="server/ws"):
            await ws.close(1008)
            return

        # ── Locality check (FX-83) ─────────────────────────────────────────
        # When dev stub / mock is active, a cloudflared tunnel also connects
        # from 127.0.0.1 and would receive an admin session.  Close BEFORE
        # accept so the rejection is at the HTTP upgrade level (code 1008).
        # Gate-approved WebSockets (scope["fm_gate_ok"] set by
        # TunnelGateMiddleware) are allowed through.
        # In production (no dev flags) real auth (T-42) handles trust; skip.
        from floormon.server.locality import is_local_or_gate_ok
        from floormon.server.auth import dev_stub_enabled
        from floormon.server.api_v1 import mock_enabled
        if (dev_stub_enabled() or mock_enabled()):
            if not is_local_or_gate_ok(ws):
                await ws.close(1008)
                return

        await ws.accept()
        session: dict | None = None

        # ── 1. Expect hello{v:1, floor_id} ────────────────────────────────
        try:
            raw = await ws.receive_text()
            msg = json.loads(raw)
        except Exception:
            await ws.send_text(json.dumps({"v": PROTOCOL_VERSION, "kind": "error",
                                            "code": "bad_message", "msg": "expected JSON"}))
            await ws.close()
            return

        # Protocol version check.
        if msg.get("v") != PROTOCOL_VERSION:
            await ws.send_text(json.dumps({
                "v": PROTOCOL_VERSION,
                "kind": "error",
                "code": "version_mismatch",
                "msg": f"server speaks v{PROTOCOL_VERSION}; client sent v{msg.get('v')}",
            }))
            await ws.close()
            return

        if msg.get("kind") != "hello":
            await ws.send_text(json.dumps({"v": PROTOCOL_VERSION, "kind": "error",
                                            "code": "bad_message", "msg": "expected hello"}))
            await ws.close()
            return

        # Auth check (stub passes when FM_DEV_STUB_AUTH=1).
        # For WS we pass a fake Request wrapper — real auth (T-42) reads cookies.
        session = _verifier.verify(ws)  # type: ignore[arg-type]
        if session is not None and accounts is not None and session["role"] not in _IT_ROLES:
            session = None          # network status is for IT only
        if session is None:
            await ws.send_text(json.dumps({"v": PROTOCOL_VERSION, "kind": "error",
                                            "code": "unauthorized", "msg": "no valid session"}))
            await ws.close()
            return

        floor_id: str = msg.get("floor_id", "")

        # ── 2. Send snapshot ───────────────────────────────────────────────
        snapshot = _build_snapshot(_floor, store)
        await ws.send_text(json.dumps({
            "v": PROTOCOL_VERSION,
            "kind": "snapshot",
            **snapshot,
        }))

        # ── 3. Subscribe to bus and relay events ───────────────────────────
        q = _bus.subscribe()
        checked = time.monotonic()
        try:
            while True:
                # A disabled or signed-out user must not keep receiving events.
                if accounts is not None and time.monotonic() - checked >= WS_RECHECK_SEC:
                    checked = time.monotonic()
                    current = await asyncio.to_thread(_verifier.verify, ws)
                    if current is None or current["role"] not in _IT_ROLES:
                        await ws.send_text(json.dumps({
                            "v": PROTOCOL_VERSION, "kind": "error",
                            "code": "unauthorized", "msg": "the session ended"}))
                        break
                try:
                    event = q.get_nowait()
                except Exception:
                    # Queue is empty — wait for next event without blocking receive.
                    # Use asyncio.wait with timeout to also allow client→server messages.
                    done, _ = await asyncio.wait(
                        [asyncio.ensure_future(q.get()),
                         asyncio.ensure_future(ws.receive_text())],
                        return_when=asyncio.FIRST_COMPLETED,
                        timeout=WS_RECHECK_SEC,
                    )
                    # Cancel the task that did NOT complete.
                    for task in _:
                        task.cancel()
                    if not done:
                        # Ping keepalive.
                        try:
                            await ws.send_text(json.dumps({"v": PROTOCOL_VERSION,
                                                            "kind": "ping"}))
                        except Exception:
                            break
                        continue
                    result = done.pop().result()
                    if isinstance(result, str):
                        # Client sent a message.
                        _handle_client_message(result, session)
                        continue
                    event = result

                # q was evicted by backpressure — disconnect slow client.
                if q not in _bus._subscribers:
                    await ws.send_text(json.dumps({"v": PROTOCOL_VERSION, "kind": "error",
                                                    "code": "backpressure",
                                                    "msg": "client too slow"}))
                    break

                await ws.send_text(json.dumps({
                    "v": PROTOCOL_VERSION,
                    "kind": "event",
                    "event": event.payload,
                }))

        except WebSocketDisconnect:
            pass
        except Exception as e:
            log.warning("ws: unexpected error for %s: %s", floor_id, e)
        finally:
            _bus.unsubscribe(q)

    # ── /ingest/events ──────────────────────────────────────────────────────

    @app.post("/ingest/events")
    async def ingest_events(request: Request) -> JSONResponse:
        # Proxied requests (marker set by proxy layer) are always remote — blocked.
        # The real localhost-only enforcement is at the ASGI server binding
        # (uvicorn --host 127.0.0.1); this check is defense-in-depth for direct access.
        # "testclient" is Starlette's test-framework synthetic host, treated as local.
        _LOCAL_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})
        client_host = (request.client.host if request.client else "")
        is_proxied = getattr(request.state, "is_proxied", False)
        if is_proxied or client_host not in _LOCAL_HOSTS:
            raise HTTPException(status_code=403, detail="ingest only from localhost")

        raw_body = await request.body()
        try:
            body = json.loads(raw_body)
        except json.JSONDecodeError:
            raise HTTPException(status_code=422, detail="invalid JSON")

        # Reject non-object bodies (list, string, etc.) before passing to validate.
        # WHY 400 not 422: the payload shape is fundamentally wrong, not a schema error.
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be a JSON object")

        key_id = request.headers.get("X-Collector-Key-ID", "")
        nonce = request.headers.get("X-Collector-Nonce", "")
        ts = request.headers.get("X-Collector-TS", "")
        signature = request.headers.get("X-Collector-Sig", "")

        _gate.validate(body, key_id, nonce, ts, signature, raw_body)

        # Enqueue to bus for the analyzer and WS hub.
        from floormon.bus import Event as BusEvent
        await _bus.publish(BusEvent(kind=body.get("kind", ""), payload=body))

        return JSONResponse({"ok": True})

    # ── health ──────────────────────────────────────────────────────────────

    @app.get("/health")
    async def health() -> JSONResponse:
        return JSONResponse({"ok": True, "v": PROTOCOL_VERSION})

    # ── API v1 router (T-09c) ───────────────────────────────────────────────
    # Include always; mock routes inside the router return 404 when FM_MOCK_API≠1.
    from floormon.server.api_v1 import create_router as _create_v1_router
    from floormon.server.api_v1 import install_error_envelope
    from floormon.server.mock_api import get_mock_store as _get_mock_store
    from floormon.server.auth_api import mode_router as _auth_mode_router
    if accounts is not None:
        from floormon.accounts.google import GoogleLogin, config_path
        from floormon.server.auth_api import google_router as _google_router
        google = google or GoogleLogin(config_path())   # idle until the client file exists
        app.include_router(_google_router(
            accounts, google, public_base_url=public_base_url,
            secure_cookie=public_base_url.startswith("https://")))
    app.include_router(_auth_mode_router(
        "password" if accounts is not None else "demo", accounts, google))
    _api_router = _create_v1_router(
        store=store,
        mock_store=_get_mock_store(),
        allowed_origins=_allowed_origins,
        verifier=_verifier,
    )
    if monitoring:
        # Before the mock routes: /devices must be the live one.
        from floormon.server.audit import AuditTrail
        from floormon.server.monitor_api import create_router as _create_monitor_router
        app.state.audit = AuditTrail(store)
        from floormon.printers.status import Printers as _Printers
        from floormon.server.monitor_api import device_rows as _device_rows
        from floormon.server.printer_api import create_router as _create_printer_router
        app.state.printers = _Printers(lambda: _device_rows(_floor, user_floors, store))
        app.include_router(_create_printer_router(printers=app.state.printers, verifier=_verifier))
        from floormon.devices.addresses import AddressBook as _AddressBook
        from floormon.server.address_api import create_router as _create_address_router
        # One MAC per device, in the device table when there is PostgreSQL: the address page, the floor plan and the relocation checker read the same thing.
        from floormon.devices.addresses import SharedMacs as _SharedMacs
        from floormon.devices.relocation.store import PgStore as _RelocationPgStore
        _rpool = getattr(store, "pool", None)
        _rstore = _RelocationPgStore(_rpool) if _rpool is not None else None
        app.state.addresses = _AddressBook(
            Path(address_book) if address_book else None,
            lambda: _device_rows(_floor, user_floors, store),
            macs=_SharedMacs(_rstore) if _rstore is not None else None)
        app.include_router(_create_address_router(
            book=app.state.addresses, verifier=_verifier, allowed_origins=_allowed_origins,
            granted=_rstore.granted if _rstore is not None else None))
        def _forget_devices(device_ids: set[str], keep_mac: bool = False) -> None:   # a person took them off a floor plan
            checker = getattr(app.state, "relocation", None)
            if checker is not None:                          # first: its running round must be over before the rows are cleared
                checker.forget(device_ids)
            app.state.addresses.forget(device_ids, keep_mac=keep_mac)
        if user_floors is not None:
            user_floors.on_removed = _forget_devices
        from floormon.devices.ip_overview import IpOverview as _IpOverview
        from floormon.server.ip_api import create_router as _create_ip_router
        app.state.ip_overview = _IpOverview(
            Path(address_book).with_name("ip_overview.json") if address_book else None,
            lambda: _device_rows(_floor, user_floors, store),
            addresses=lambda: app.state.addresses.listed(),
            ot=_rstore.flags if _rstore is not None else dict,
            has_plan=lambda: bool(app.state.ip_plan.get()["networks"]))
        app.include_router(_create_ip_router(overview=app.state.ip_overview, verifier=_verifier, allowed_origins=_allowed_origins))
        from floormon.assets.register import AssetBook as _AssetBook
        from floormon.server.asset_api import create_router as _create_asset_router
        app.state.assets = _AssetBook(
            Path(assets_file) if assets_file else None,
            lambda: _device_rows(_floor, user_floors, store),
            rules_path=(Path(assets_file).with_name("asset_rules.yaml") if assets_file and Path(assets_file).with_name("asset_rules.yaml").exists() else None))
        from floormon.devices.ip_plan import IpPlanBook as _IpPlanBook
        from floormon.work.notices import has_channel as _has_channel
        from floormon.server.ip_plan_api import create_router as _create_ip_plan_router
        app.state.ip_plan = _IpPlanBook(Path(address_book).with_name("ip_plan.json") if address_book else None, old_ranges=app.state.assets.old_ranges)

        def _marked_ot() -> dict:
            try:
                return _rstore.flags() if _rstore is not None else {}
            except Exception as exc:  # noqa: BLE001 - the database is away
                log.warning("ip plan: OT marks unreadable: %s", type(exc).__name__)
                return {}

        def _plan_devices() -> list[dict]:                  # what the plan is judged against: the floor plans, with the register's department and the OT mark
            marked = _marked_ot()
            return [{**r, "id": r["device_id"], "ot": bool(marked.get(r["device_id"]))} for r in app.state.assets.assets() if r.get("on_plan")]
        app.state.assets.ip_plan = lambda: (app.state.ip_plan.get(), _marked_ot())
        from floormon.devices.ip_watch import IpWatch as _IpWatch

        def _watched_plan_devices() -> list[dict]:          # unlike the page: unreadable marks stop the round, or warnings would come and go
            marked = _rstore.flags() if _rstore is not None else {}
            return [{**r, "id": r["device_id"], "ot": bool(marked.get(r["device_id"]))} for r in app.state.assets.assets() if r.get("on_plan")]
        app.state.ip_watch = _IpWatch(
            Path(address_book).with_name("ip_alerts.json") if address_book else None, app.state.ip_plan.get, _watched_plan_devices,
            open_ticket=lambda actor, data: app.state.work.open_ticket(actor, data), list_tickets=lambda: app.state.work.tickets(False))
        app.include_router(_create_ip_plan_router(
            book=app.state.ip_plan, devices=_plan_devices, verifier=_verifier, allowed_origins=_allowed_origins,
            granted=(lambda: _rstore.granted("ip.manage")) if _rstore is not None else None, ask=app.state.addresses.answers_at,
            watch=app.state.ip_watch, can_tell=lambda: _has_channel(app.state)))
        app.include_router(_create_asset_router(
            book=app.state.assets, ask=app.state.addresses.answers_at, verifier=_verifier,
            allowed_origins=_allowed_origins))
        from floormon.inventory.book import Inventory as _Inventory
        from floormon.server.inventory_api import create_router as _create_inventory_router

        def _covering(labels, moment):
            changes = getattr(app.state, "changes", None)          # only there when accounts are
            try:
                return changes.covering(labels, moment) if changes is not None else []
            except Exception:  # noqa: BLE001 - the change store may not be ready: nothing is covered, nothing is claimed
                return []

        app.state.inventory = _Inventory(
            Path(assets_file).parents[1] / "inventory" / "inventory.json" if assets_file else None,
            lambda: app.state.assets.assets(), covering=_covering,
            audit=lambda event, **fields: log.info("inventory: %s %s", event, sorted(fields)))
        app.include_router(_create_inventory_router(
            inventory=app.state.inventory, verifier=_verifier, allowed_origins=_allowed_origins))
        from floormon.devices.moves import MoveBook as _MoveBook
        from floormon.server.move_api import create_router as _create_move_router
        app.state.moves = _MoveBook(
            Path(moves_file) if moves_file else None,
            lambda: _device_rows(_floor, user_floors, store),
            found_at=app.state.addresses.moved_to,
            ranges=lambda: app.state.assets.view()["plan"]["ranges"])
        def _moving_now() -> set:
            return {m["device_id"] for m in app.state.moves.listed()["moves"] if m["state"] == "moving"}
        if user_floors is not None:
            user_floors.moving = _moving_now
        app.include_router(_create_move_router(
            book=app.state.moves, verifier=_verifier, allowed_origins=_allowed_origins))
        from floormon.server.watch_api import create_router as _create_watch_router
        from floormon.watch.book import WatchBook as _WatchBook
        app.state.watch = _WatchBook(Path(watch_file) if watch_file else None)
        app.include_router(_create_watch_router(
            book=app.state.watch, verifier=_verifier, allowed_origins=_allowed_origins))
        from floormon.server.assistant_api import create_router as _create_assistant_router
        app.include_router(_create_assistant_router(
            store=store, floor_data=_floor, user_floors=user_floors,
            verifier=_verifier, allowed_origins=_allowed_origins, printers=app.state.printers,
            addresses=app.state.addresses))
        from floormon.server.work_api import build_service as _work_service
        from floormon.server.work_api import create_router as _create_work_router
        app.state.work = _work_service(store, _floor, user_floors, accounts)
        app.include_router(_create_work_router(
            service=app.state.work, verifier=_verifier, allowed_origins=_allowed_origins))
        from floormon.remote import repo as _remote_repo
        from floormon.remote.service import RemoteService as _RemoteService
        from floormon.server.remote_api import create_router as _create_remote_router
        _pool = getattr(store, "pool", None)
        app.state.remote = _RemoteService(
            _remote_repo.PgRepo(_pool) if _pool is not None else _remote_repo.MemoryRepo(),
            app.state.work)
        app.include_router(_create_remote_router(
            remote=app.state.remote, verifier=_verifier, allowed_origins=_allowed_origins,
            lan_url=lan_url))
        if accounts is not None:
            from floormon.server.lan_api import create_router as _create_lan_router
            app.include_router(_create_lan_router(
                verifier=_verifier, allowed_origins=_allowed_origins))
        from floormon.kb.book import KnowledgeBook as _KnowledgeBook
        from floormon.server.kb_api import create_router as _create_kb_router
        app.state.knowledge = _KnowledgeBook(Path(knowledge_file) if knowledge_file else None)
        app.state.work.knowledge = app.state.knowledge        # the AI first look uses it
        app.include_router(_create_kb_router(
            book=app.state.knowledge, work=app.state.work, verifier=_verifier,
            allowed_origins=_allowed_origins))
        from floormon.server import ai_config as _ai_config
        from floormon.files.book import FileAccess as _FileAccess
        from floormon.files.guard import never_given as _never_given
        from floormon.server.files_api import create_router as _create_files_router
        # This system's own folders (code, data, keys) are never given to the AI.
        _own = [Path(__file__).resolve().parents[2], _ai_config._secrets_dir()]
        _own += [Path(p) for p in (files_dir, os.getenv("FM_USER_FLOORS_DIR")) if p]
        app.state.files = _FileAccess(Path(files_dir) if files_dir else None,
                                      forbidden=_never_given(extra=_own))
        app.include_router(_create_files_router(
            files=app.state.files, verifier=_verifier, allowed_origins=_allowed_origins))
        from floormon.server.auto_api import create_router as _create_auto_router
        from floormon.work.auto import AutoApproval as _AutoApproval

        def _is_staff(username: str) -> bool:
            user = accounts.repo.get_user(username) if accounts is not None and username else None
            return bool(user and user["status"] == "active" and user["role"] == "dept_member")

        def _staff() -> list[dict]:
            found = accounts.repo.list_users() if accounts is not None else []
            return [{"username": u["username"], "name": u["name"]} for u in found
                    if u["status"] == "active" and u["role"] == "dept_member"]

        def _auto_record(actor: str, action: str, target: str = "", **detail: Any) -> None:
            trail = getattr(app.state, "audit", None)
            if trail is not None:
                trail.record(actor, action, target, **detail)

        app.state.auto = _AutoApproval(
            Path(auto_file) if auto_file else None, app.state.work, is_staff=_is_staff,
            remote=lambda: app.state.remote, record=_auto_record)
        app.state.remote.auto_gate = app.state.auto.still_allows
        from floormon.work.profile import Profiles as _Profiles

        def _person(username: str) -> dict | None:
            if not _is_staff(username):
                return None
            return {"dept": accounts.repo.get_user(username).get("dept", "")}

        app.state.work.jobs_of = app.state.remote.history
        from floormon.work.attachments import Attachments as _Attachments
        app.state.work.attachments = _Attachments(
            Path(attachments_dir) if attachments_dir else None, app.state.work)
        app.state.work.profiles = _Profiles(
            Path(profile_file) if profile_file else None, app.state.work, person=_person,
            jobs=app.state.remote.history)
        app.include_router(_create_auto_router(
            approval=app.state.auto, remote=lambda: app.state.remote, staff=_staff,
            verifier=_verifier, allowed_origins=_allowed_origins))
        from floormon.insight.service import Insight as _Insight
        from floormon.server.insight_api import create_router as _create_insight_router

        def _departments() -> dict[str, str]:
            found = accounts.repo.list_users() if accounts is not None else []
            return {u["username"]: u["dept"] for u in found}

        app.state.insight = _Insight(
            Path(insight_file) if insight_file else None, app.state.work, store,
            departments=_departments, remote=lambda: app.state.remote)
        app.include_router(_create_insight_router(
            insight=app.state.insight, verifier=_verifier, allowed_origins=_allowed_origins))
        if accounts is not None:
            from datetime import datetime as _datetime, timezone as _timezone
            from floormon.approvals import repo as _approval_repo
            from floormon.approvals.service import Approvals as _Approvals
            from floormon.authz.core import AccountsDirectory as _Directory, Authz as _Authz, approval_hooks as _hooks
            from floormon.server.approval_api import create_router as _create_approval_router
            from floormon.server.stepup import StepUp as _StepUp
            _step = _StepUp()                    # shared by the approval requests and the changes
            _authz = _Authz(_Directory(accounts, app.state.work))
            _before, _again = _hooks(_authz)
            _apool = getattr(store, "pool", None)
            app.state.approvals = _Approvals(
                _approval_repo.PgRepo(_apool) if _apool is not None else _approval_repo.MemoryRepo(),
                clock=lambda: _datetime.now(_timezone.utc), authorize=_before, reauthorize=_again,
                audit=lambda event, **fields: log.info("approvals: %s %s", event, sorted(fields)))
            app.include_router(_create_approval_router(
                approvals=app.state.approvals, accounts=accounts, verifier=_verifier, authz=_authz,
                allowed_origins=_allowed_origins, step_up=_step))
            from floormon.change import repo as _change_repo
            from floormon.change.service import Changes as _Changes
            from floormon.server.change_api import create_router as _create_change_router
            app.state.changes = _Changes(
                _change_repo.PgRepo(_apool) if _apool is not None else _change_repo.MemoryRepo(),
                audit=lambda event, **fields: log.info("changes: %s %s", event, sorted(fields)),
                admins=(lambda: {u["username"] for u in accounts.repo.list_users() if u["role"] == "it_admin" and u["status"] == "active"})
                if accounts is not None else None)
            app.include_router(_create_change_router(changes=app.state.changes, verifier=_verifier,
                                                      allowed_origins=_allowed_origins, step_up=_step))
            from floormon.problem import repo as _problem_repo
            from floormon.problem.service import Problems as _Problems
            from floormon.server.problem_api import create_router as _create_problem_router

            def _signals() -> list[dict]:
                try:
                    return app.state.insight.signal_list()
                except Exception:  # noqa: BLE001 - no tickets yet or the store is not ready: no patterns, not a failure
                    return []

            def _change_of(change_id: str):
                try:
                    return app.state.changes.get(change_id)
                except Exception:  # noqa: BLE001
                    return None

            app.state.problems = _Problems(
                _problem_repo.PgRepo(_apool) if _apool is not None else _problem_repo.MemoryRepo(),
                signals=_signals, change_of=_change_of,
                audit=lambda event, **fields: log.info("problems: %s %s", event, sorted(fields)))
            app.include_router(_create_problem_router(problems=app.state.problems, verifier=_verifier,
                                                       allowed_origins=_allowed_origins))
        from floormon.server.ransom_api import create_router as _create_ransom_router
        from floormon.watch.ransom import RansomWatch as _RansomWatch
        app.state.ransom = _RansomWatch(Path(ransom_dir) if ransom_dir else None, store)
        app.include_router(_create_ransom_router(
            watch=app.state.ransom, verifier=_verifier, allowed_origins=_allowed_origins))
        if accounts is not None:
            from floormon.server.setup_core_api import create_router as _create_setup_core_router
            from floormon.setup.bootstrap import Bootstrap as _Bootstrap
            from floormon.setup.config_store import ConfigStore as _ConfigStore
            app.state.bootstrap = _Bootstrap(accounts, Path(setup_dir) if setup_dir else None,
                                             audit=lambda event, **fields: log.info("setup: %s", event))
            app.state.config = _ConfigStore((Path(setup_dir) if setup_dir else Path(__file__).resolve().parents[2] / "data" / "setup") / "config",
                                            audit=lambda event, **fields: log.info("config: %s %s", event, sorted(fields)))
            app.include_router(_create_setup_core_router(
                boot=app.state.bootstrap, config=app.state.config, verifier=_verifier, allowed_origins=_allowed_origins))
        import tempfile as _tempfile
        from floormon.hardening import switches as _switches
        from floormon.health import checks as _health, diagnostics as _diagnostics
        from floormon.health.watch import HealthWatch as _HealthWatch
        from floormon.server.health_api import create_router as _create_health_router
        _root = Path(__file__).resolve().parents[2]

        from floormon.backup.core import Backups as _Backups
        _backups = _Backups(_root / "data" / "backups")
        _backup_judge = _backups.judge

        def _look_health() -> dict:
            return _health.run_all(paths=[_root / "data", _root, Path(_tempfile.gettempdir())], store=store,
                                   tasks=list(getattr(app.state, "tasks", [])), switch_state=_switches.state(),
                                   backup_judge=_backup_judge)

        def _make_bundle(report: dict) -> bytes:
            config = getattr(app.state, "config", None)
            versions = {}
            for name in (config.names() if config is not None else []):
                rows = config.history(name)
                versions[name] = rows[0]["version"] if rows else None
            return _diagnostics.build(health=report, switch_state=_switches.state(), env_names=sorted(os.environ),
                                      config_versions=versions, log_lines=list(_diagnostics.RING.lines))

        app.state.health_watch = _HealthWatch(store, _look_health)
        app.include_router(_create_health_router(look=_look_health, bundle=_make_bundle, verifier=_verifier))
        from floormon.report.service import Reports as _Reports
        from floormon.server.report_api import create_router as _create_report_router
        _live = lambda name: getattr(app.state, name, None)       # noqa: E731 - some parts exist only when accounts do
        app.state.reports = _Reports(
            _root / "data" / "report" / "settings.json", _root / "data" / "report" / "saved",
            {"health": lambda days: _look_health(),
             "insight": lambda days: _live("insight").view(days),
             "changes": lambda days: _live("changes").statistics(),
             "problems": lambda days: _live("problems").statistics(),
             "inventory": lambda days: _live("inventory").fleet(),
             "backup": lambda days: _backups.judge()})
        app.include_router(_create_report_router(reports=app.state.reports, verifier=_verifier, allowed_origins=_allowed_origins))
        if accounts is not None:
            from floormon.server.hardening_api import create_router as _create_hardening_router
            app.include_router(_create_hardening_router(accounts=accounts, verifier=_verifier))
        from floormon.server.setup_api import create_router as _create_setup_router
        if accounts is not None:
            app.include_router(_create_setup_router(
                accounts=accounts, store=store, floor_data=_floor, user_floors=user_floors,
                verifier=_verifier))
        from floormon.lan.board import Board as _Board
        from floormon.server.board_api import create_router as _create_board_router
        app.state.board = _Board(Path(board_file) if board_file else None)
        app.include_router(_create_board_router(
            board=app.state.board, verifier=_verifier, allowed_origins=_allowed_origins))
        from floormon.server.filedoctor_api import create_router as _create_doctor_router
        from floormon.server.zone_api import create_router as _create_zone_router
        from floormon.zones import envcheck as _envcheck, load_zones as _load_zones
        from floormon.zones.findings import Findings as _Findings
        _zone_dir = Path(assets_file).parents[1] / "zones" if assets_file else None
        app.state.zone_findings = _Findings()
        app.state.zones = _load_zones(_zone_dir / "zones.yaml") if _zone_dir else _load_zones("")
        app.include_router(_create_zone_router(
            zones=app.state.zones, env_file=(_zone_dir / "zone_env.json") if _zone_dir else Path("zone_env.json"),
            findings=app.state.zone_findings, approvals=getattr(app.state, "approvals", None), verifier=_verifier))
        from floormon.audit.store import AuditStore as _AuditStore
        from floormon.server.audit_api import create_router as _create_audit_router
        _audit_dir = Path(assets_file).parents[1] / "audit" if assets_file else None
        app.state.audit_store = _AuditStore((_audit_dir / "audit.json") if _audit_dir else None)
        app.include_router(_create_audit_router(
            scope_file=(_audit_dir / "audit_scope.yaml") if _audit_dir else Path("audit_scope.yaml"), store=app.state.audit_store,
            registered=lambda: _device_rows(_floor, user_floors, store), work=app.state.work, verifier=_verifier,
            allowed_origins=_allowed_origins, zone_of=lambda ip: app.state.zones.zone_of(ip).id))
        from floormon.secscan.code import CodeBook as _CodeBook
        from floormon.secscan.service import SecScan as _SecScan
        from floormon.server.secscan_api import create_router as _create_secscan_router

        def _attached_files() -> list[tuple[int, dict]]:
            kept = app.state.work.attachments
            return [(row["ticket_id"], meta) for row in app.state.work.repo.list_tickets(True, 100_000)
                    for meta in kept.files(row["ticket_id"])]

        app.state.secscan = _SecScan(
            {"accounts": lambda: accounts.list_users(), "backup": lambda: _backups.judge(),
             "watch": lambda: app.state.watch.listed(), "devices": lambda: app.state.audit_store.last(),
             "door": lambda: app.state.lan.state(), "switches": _switches.state, "files": _attached_files},
            Path(assets_file).parents[1] / "secscan" / "last.json" if assets_file else None,
            code=_CodeBook(Path(assets_file).parents[1] / "secscan" / "code_folders.json" if assets_file else None,
                           forbidden=_never_given(extra=_own)))
        app.include_router(_create_secscan_router(
            scan=app.state.secscan, work=app.state.work, verifier=_verifier, allowed_origins=_allowed_origins))
        from floormon.server.dept_api import create_router as _create_dept_router
        _dept_dir = Path(assets_file).parents[1] / "departments" if assets_file else Path("departments")

        def _dept_members() -> dict[str, int]:
            counts: dict[str, int] = {}
            for dept in _departments().values():
                counts[dept] = counts.get(dept, 0) + 1
            return counts

        app.include_router(_create_dept_router(
            config_file=_dept_dir / "departments.yaml", commands=_dept_dir / "commands", approvals=getattr(app.state, "approvals", None),
            verifier=_verifier, allowed_origins=_allowed_origins, members=_dept_members))
        from floormon.server.policy_api import create_router as _create_policy_router
        from floormon.departments.core import load_departments as _load_departments
        from floormon.setup.policy import DEFAULT_TOOLS as _DEFAULT_TOOLS

        def _dept_config():
            try:
                return _load_departments(_dept_dir / "departments.yaml")
            except Exception:  # noqa: BLE001 - no usable file: nothing is known
                return None

        app.include_router(_create_policy_router(
            verifier=_verifier, allowed_origins=_allowed_origins, known_clis=lambda: frozenset({"claude", "codex"}),
            known_departments=lambda: frozenset((_dept_config().departments if _dept_config() else {}).keys()),
            known_tools=lambda: frozenset(_DEFAULT_TOOLS) | frozenset(t for d in (_dept_config().departments.values() if _dept_config() else ()) for t in d.tools)))
        from floormon.server.fieldorder_api import create_router as _create_fieldorder_router
        from floormon.workorder.service import WorkOrders as _WorkOrders
        _wo_file = Path(assets_file).parents[1] / "workorders" / "fieldorders.json" if assets_file else None
        def _feedback_to_case_log(entry: dict) -> None:
            tail = str(entry["playbook_id"]).removeprefix("guide-")
            app.state.knowledge.add_step_feedback(
                entry["by"], wo_id=entry["wo_id"], case_id=entry["case_id"], guide_id=int(tail) if tail.isdigit() else 0,
                device_id=entry["device_id"], step_id=entry["step_id"], verdict=entry["verdict"], note=entry["note"])

        app.state.fieldorders = _WorkOrders(_wo_file, audit=lambda event, **fields: log.info("fieldorders: %s %s", event, sorted(fields)),
                                            on_feedback=_feedback_to_case_log)

        def _guide_row(number: int):
            try:
                row = app.state.knowledge._guide(number)
            except Exception:  # noqa: BLE001 - no such guide
                return None
            return {**row, "id": number}

        app.include_router(_create_fieldorder_router(orders=app.state.fieldorders, floor=lambda: _floor, guide=_guide_row,
                                                     verifier=_verifier, allowed_origins=_allowed_origins,
                                                     history=app.state.knowledge.device_history))
        import json as _json
        from floormon.devices.location import LocationBook as _LocationBook
        from floormon.server.location import create_router as _create_location_router
        _loc_dir = Path(assets_file).parents[1] / "location" if assets_file else None

        def _outlets() -> dict:
            try:
                data = _json.loads((_loc_dir / "outlets.json").read_text(encoding="utf-8")) if _loc_dir else {}
                return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
            except (OSError, ValueError):
                return {}

        from floormon.devices.relocation.tickets import MoveTickets as _MoveTickets

        def _watched_devices() -> set:
            """Devices set to get a ticket by themselves when found elsewhere: a list of ids in location/ticket_on_move.json (the table column has no reader yet).  Missing or broken = none."""
            try:
                data = _json.loads((_loc_dir / "ticket_on_move.json").read_text(encoding="utf-8")) if _loc_dir else []
                return {x for x in data if isinstance(x, str)} if isinstance(data, list) else set()
            except (OSError, ValueError):
                return set()

        # ONE object for the whole system (its lock is per object and the database has no unique key)
        app.state.move_tickets = _MoveTickets(
            app.state.work.open_ticket, lambda: app.state.work.tickets(False), watched=lambda device_id: device_id in _watched_devices(),
            audit=lambda event, **fields: log.info("move tickets: %s %s", event, sorted(fields)))
        app.state.location = _LocationBook(
            (_loc_dir / "location.json") if _loc_dir else None, outlets=_outlets(),
            ticket_gate=lambda device_id, room, by: app.state.move_tickets.for_declared_move(device_id, room, by=by),
            rooms=lambda: {r.get("id") for r in _floor.get("rooms", []) if r.get("id")} | {d.get("room") for d in _device_rows(_floor, user_floors, store) if d.get("room")},
            audit=lambda event, **fields: log.info("location: %s %s", event, sorted(fields)))
        from floormon.devices.relocation.watcher import RelocationWatcher as _RelocationWatcher
        from floormon.devices.ip_plan import PlanError as _IpPlanError, room_ranges as _room_ranges

        def _relocation_plan():
            try:
                return _room_ranges(app.state.ip_plan.get())
            except _IpPlanError:                            # damaged: judged without a plan, as when there is none
                return None
        app.state.relocation = _RelocationWatcher(lambda: _device_rows(_floor, user_floors, store), app.state.location, app.state.move_tickets,
                                                    plan=_relocation_plan, owner_of=app.state.addresses.owner_at, mac_at=app.state.addresses.answers_at, store=_rstore,
                                                    moving=_moving_now)
        app.include_router(_create_location_router(book=app.state.location, verifier=_verifier, allowed_origins=_allowed_origins))
        from floormon.server.qr_api import create_router as _create_qr_router
        app.include_router(_create_doctor_router(verifier=_verifier, allowed_origins=_allowed_origins))
        app.include_router(_create_qr_router(work=app.state.work, verifier=_verifier))
        from floormon.server.triage_api import create_router as _create_triage_router
        from floormon.server.attach_api import create_router as _create_attach_router
        app.include_router(_create_attach_router(
            service=app.state.work, verifier=_verifier, allowed_origins=_allowed_origins))
        app.include_router(_create_triage_router(
            service=app.state.work, store=store, floor_data=_floor, user_floors=user_floors,
            verifier=_verifier, allowed_origins=_allowed_origins, printers=app.state.printers,
            addresses=app.state.addresses, approval=app.state.auto))
        app.include_router(_create_monitor_router(
            store=store, bus=_bus, floor_data=_floor, user_floors=user_floors,
            verifier=_verifier, allowed_origins=_allowed_origins,
            irc_configured=irc_configured,
            device_flags=getattr(getattr(app.state, "relocation", None), "store", None),
            in_conflict=lambda device_id: bool(getattr(app.state, "addresses", None) and app.state.addresses.in_conflict(device_id)),
            role_of=(lambda name: next((u.get("role") for u in accounts.list_users() if u.get("username") == name), None)) if accounts is not None else None))
    if accounts is not None:
        # Before the mock routes: users and departments must be the real ones.
        from floormon.server.audit import AuditTrail
        from floormon.server.auth_api import create_router as _create_auth_router
        if not hasattr(app.state, "audit") and hasattr(store, "write_audit"):
            app.state.audit = AuditTrail(store)
        app.include_router(_create_auth_router(
            accounts, allowed_origins=_allowed_origins,
            secure_cookie=public_base_url.startswith("https://"), lan_url=lan_url))
    app.include_router(_api_router)
    install_error_envelope(app)

    # ── the user's own floor plans (only when run.py provides the service) ──
    if user_floors is not None:
        from floormon.userfloors.api import create_router as _create_floors_router
        def _may_forget_mac(session: dict) -> bool:      # the MAC right, as on the MAC routes
            table = getattr(getattr(app.state, "relocation", None), "store", None)
            return (session.get("role") in ("admin", "it_admin", "it_staff") and table is not None
                    and session.get("user_id") in table.granted())

        app.include_router(_create_floors_router(
            user_floors, verifier=_verifier, allowed_origins=_allowed_origins,
            vision=floor_vision, may_forget_mac=_may_forget_mac))

    # ── SIWC OAuth callback router (T-80 provider auth) ─────────────────────
    # Mounts GET /auth/callback at root (not under /api/v1/) because the OAuth
    # redirect_uri must match exactly what the authorization server expects.
    # WHY separate from api_v1: callback is at root path, not under /api/v1/.
    from floormon.server.siwc import create_callback_router as _create_siwc_router
    _siwc_router = _create_siwc_router()
    app.include_router(_siwc_router)

    return app


# ── helpers ───────────────────────────────────────────────────────────────────

def _build_snapshot(floor_data: dict, store: Any) -> dict:
    """Build the snapshot payload for a new WS subscriber.

    Returns floor metadata + current device statuses + open incidents.
    """
    statuses: list[dict] = []
    open_incidents: list[dict] = []

    if store is not None:
        try:
            for ds in store.list_device_statuses() if hasattr(store, "list_device_statuses") else []:
                statuses.append({
                    "device_id": ds.device_id,
                    "status": ds.status,
                    "since": ds.since.isoformat() if hasattr(ds.since, "isoformat") else str(ds.since),
                })
            active = [i for state in ("open", "acknowledged")
                      for i in store.list_incidents(status=state)]
            for inc in active:
                open_incidents.append({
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
                })
        except Exception as exc:
            log.warning("snapshot: store query failed: %s", exc)

    return {
        "floor": floor_data,
        "statuses": statuses,
        "open_incidents": open_incidents,
    }


def _handle_client_message(raw: str, session: dict) -> None:
    """Process a client→server WS message (best-effort; errors are logged)."""
    try:
        msg = json.loads(raw)
    except Exception:
        return
    kind = msg.get("kind")
    if kind == "ack_incident":
        log.info("ack_incident from %s: %s", session.get("user_id"), msg.get("incident_id"))
    elif kind == "chat_send":
        log.info("chat_send from %s", session.get("user_id"))
    # Other kinds are silently ignored (forward-compat).
