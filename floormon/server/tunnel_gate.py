"""Access-key gate for showing the demo through a temporary public tunnel.

WHY this exists: the demo server runs with the dev stub login (everyone is
it_admin) and mock routes.  That is only safe on 127.0.0.1.  A tunnel such as
`cloudflared --url` forwards internet traffic to 127.0.0.1, so the loopback
check no longer protects anything.  With FM_TUNNEL_TOKEN set, this gate:

  * refuses every HTTP request and WebSocket without the key (403 / close 1008),
  * accepts the key once as ?k=<key>, then moves it into an HttpOnly cookie and
    redirects to the same URL without the key (so it does not stay in history),
  * blocks all write methods even with the key — a shared link is look-only.

Pure ASGI middleware (not BaseHTTPMiddleware) because it must also see WebSockets.
"""
from __future__ import annotations

import hmac
import json
from http.cookies import SimpleCookie
from urllib.parse import parse_qsl, urlencode

COOKIE_NAME = "fm_gate"
COOKIE_MAX_AGE_S = 8 * 3600
MIN_TOKEN_LEN = 32
_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def check_token_strength(token: str) -> None:
    """Refuse short keys: the key is the only thing between the internet and an admin session."""
    if not token or len(token) < MIN_TOKEN_LEN:
        raise ValueError(f"FM_TUNNEL_TOKEN must be at least {MIN_TOKEN_LEN} characters")


def _header(scope: dict, name: bytes) -> str:
    for k, v in scope.get("headers") or []:
        if k.lower() == name:
            return v.decode("latin-1")
    return ""


def _cookie_token(scope: dict) -> str:
    jar = SimpleCookie()
    try:
        jar.load(_header(scope, b"cookie"))
    except Exception:  # malformed cookie header = no key
        return ""
    morsel = jar.get(COOKIE_NAME)
    return morsel.value if morsel else ""


class TunnelGateMiddleware:
    def __init__(self, app, token: str) -> None:
        check_token_strength(token)
        self.app = app
        self._token = token

    def _ok(self, candidate: str) -> bool:
        return bool(candidate) and hmac.compare_digest(candidate.encode(), self._token.encode())

    async def __call__(self, scope, receive, send):
        kind = scope.get("type")
        if kind not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        if kind == "websocket":
            if self._ok(_cookie_token(scope)):
                # Mark gate-approved so the app's locality check accepts this
                # forwarded WebSocket (the gate already validated the token cookie).
                scope["fm_gate_ok"] = True
                return await self.app(scope, receive, send)
            await send({"type": "websocket.close", "code": 1008})   # refused before accept
            return
        return await self._http(scope, receive, send)

    async def _http(self, scope, receive, send):
        query = parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)
        key_in_query = next((v for k, v in query if k == "k"), "")
        if key_in_query and self._ok(key_in_query):
            rest = urlencode([(k, v) for k, v in query if k != "k"])
            # One leading slash only: "//host/..." would send the browser to another site.
            location = "/" + scope.get("path", "/").lstrip("/") + (f"?{rest}" if rest else "")
            cookie = (f"{COOKIE_NAME}={self._token}; Path=/; Max-Age={COOKIE_MAX_AGE_S}; "
                      "HttpOnly; Secure; SameSite=Strict")
            return await _respond(send, 303, b"", "text/plain", [(b"location", location.encode()),
                                                                 (b"set-cookie", cookie.encode())])
        if not self._ok(_cookie_token(scope)):
            body = "403 — ต้องเปิดจากลิงก์ที่มีกุญแจ / open the link that includes the key".encode()
            return await _respond(send, 403, body, "text/plain; charset=utf-8")
        if scope.get("method", "GET").upper() in _WRITE_METHODS:
            body = json.dumps({"v": 1, "error": {"code": "read_only_demo",
                                                 "msg": "public demo link is read-only"}}).encode()
            return await _respond(send, 403, body, "application/json")
        # Mark gate-approved so the app's locality check accepts this forwarded request.
        scope["fm_gate_ok"] = True
        return await self.app(scope, receive, send)


async def _respond(send, status: int, body: bytes, ctype: str, extra: list | None = None) -> None:
    headers = [(b"content-type", ctype.encode()), (b"content-length", str(len(body)).encode()),
               (b"cache-control", b"no-store")] + (extra or [])
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
