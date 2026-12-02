"""floormon/server/locality.py — Request locality helpers (FX-83).

Shared by auth.py (_StubVerifier), api_v1.py (mock guards), and app.py (WS endpoint).
Separating this into one module prevents the same logic from living in three places
and drifting out of sync (original cause of FX-83: only SIWC had the check).
"""
from __future__ import annotations

# Headers added by tunnels / reverse proxies; presence means request is not direct-local.
_FORWARDING_HEADERS: tuple[str, ...] = (
    "x-cheng-proxy",
    "x-forwarded-for",
    "forwarded",
    "x-real-ip",
    "cf-connecting-ip",
    "cf-ray",
)

_LOOPBACK_HOSTNAMES: frozenset[str] = frozenset({"127.0.0.1", "localhost", "[::1]"})


def is_direct_local(request: object) -> bool:
    """True only for a request directly from this machine with no tunnel/proxy.

    Three-way check:
      1. Peer IP is loopback (127.x or ::1).  Starlette's TestClient uses the
         synthetic peer "testclient"; we treat that as local so unit tests that
         do not set an explicit client address still pass, while forwarding-header
         presence still triggers rejection (step 2).
      2. No forwarding headers.  A cloudflared tunnel connects from 127.0.0.1 and
         adds cf-connecting-ip / X-Forwarded-For; a request with any such header
         is therefore not direct-local regardless of peer.
      3. Host header is a loopback hostname (or absent, which the TestClient / curl
         without -H host produces; we treat absence as local rather than rejecting
         legitimate test helpers).

    WHY no dev-mode bypass: this is a security boundary that must hold even when
    the stub / mock flags are set.
    """
    client = getattr(request, "client", None)
    peer: str = (client.host if client else "") or ""

    is_test_client = peer == "testclient"
    if not (is_test_client or peer.startswith("127.") or peer == "::1"):
        return False

    headers = getattr(request, "headers", {})
    # Present is enough: a proxy header with an empty value is still a proxy header.
    if any(h in headers for h in _FORWARDING_HEADERS):
        return False

    # For the synthetic testclient peer (unit tests without explicit client=),
    # forwarding-header absence is sufficient; skip the host check.
    if is_test_client:
        return True

    host: str = (headers.get("host") or "").lower()
    if not host:
        # No Host header → test helper or curl; treat as local.
        return True
    hostname = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
    return hostname in _LOOPBACK_HOSTNAMES


def is_gate_approved(request: object) -> bool:
    """True if TunnelGateMiddleware set scope["fm_gate_ok"] on this request.

    WHY check scope, not a header: a client could forge a header; scope["fm_gate_ok"]
    is set by the middleware AFTER it validates the token cookie, so it cannot
    be forged by the remote client.
    """
    scope = getattr(request, "scope", {})
    return bool(scope.get("fm_gate_ok", False))


def is_local_or_gate_ok(request: object) -> bool:
    """True when the request is either direct-local OR gate-approved.

    Gate-approved requests are from a tunnel where FM_TUNNEL_TOKEN is set and the
    caller presented the correct cookie.  Write methods are still blocked by
    TunnelGateMiddleware before the app even sees the request.
    """
    return is_direct_local(request) or is_gate_approved(request)


# ── App-wide enforcement (FX-92) ──────────────────────────────────────────────

class _ScopeView:
    """Just enough of a Request (client, headers, scope) for is_local_or_gate_ok()."""

    def __init__(self, scope: dict) -> None:
        client = scope.get("client")
        self.client = type("C", (), {"host": client[0]})() if client else None
        self.headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                        for k, v in scope.get("headers") or []}
        self.scope = scope


class LocalityMiddleware:
    """Refuse every HTTP/WebSocket request that is neither direct-local nor gate-approved.

    WHY app-wide (FX-92): route-level guards protected only the routes that
    remembered to call them; /api/v1/status, /floors, /docs ... still answered a
    tunnel with no key.  This sits inside TunnelGateMiddleware (which marks the
    scope it approved) so a keyed tunnel demo keeps working.
    Opt-out for a future trusted reverse proxy: FM_ALLOW_FORWARDED=1 (exactly "1").
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        import os
        kind = scope.get("type")
        if kind not in ("http", "websocket") or os.getenv("FM_ALLOW_FORWARDED") == "1":
            return await self.app(scope, receive, send)
        if is_local_or_gate_ok(_ScopeView(scope)):
            return await self.app(scope, receive, send)
        if kind == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = b'{"v":1,"error":{"code":"local_only","msg":"this server only accepts requests from this machine"}}'
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode()),
                                (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})
