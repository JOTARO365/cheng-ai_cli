"""
Origin / CSRF check helper — shared by server (FastAPI WS) and gateway (websockets).

Rule (AF §5.5, §2.1, session-lead decision, fail-closed):

  Allowed set = loopback origins for the server's own port
                (http://127.0.0.1:<port> and http://localhost:<port>)
                PLUS the origin of server.public_base_url when provided
                PLUS any explicit origins from FM_ALLOWED_ORIGINS env var
                (comma-separated exact scheme://host[:port] strings).

  Missing Origin  → reject (WS close 1008 / HTTP 403)
  Origin: "null"  → reject  (opaque origin; used in file:// and cross-origin
                              redirect attacks — RFC 6454 §7.3)
  Not in allowlist → reject

No wildcards. No suffix/substring matching. Exact case-sensitive string match.

WHY fail-closed: a browser from a foreign page can initiate a WS handshake
carrying the user's session cookie. Rejecting unknown Origins prevents
cross-origin session hijacking even when CORS alone is insufficient.

Environment variable FM_ALLOWED_ORIGINS: comma-separated list of additional
exact origins (e.g. "https://cheng.example.com").  Used when the server is
accessed through a reverse proxy with a different public hostname.
"""
from __future__ import annotations

import logging
import os
from typing import Collection
from urllib.parse import urlparse

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Origin set construction
# ---------------------------------------------------------------------------


def build_allowed_origins(
    server_port: int | None = None,
    *,
    public_base_url: str | None = None,
    env_extra: str | None = None,
) -> frozenset[str]:
    """
    Build the immutable set of allowed origins.

    Args:
        server_port:    When provided, adds http://127.0.0.1:<port> and
                        http://localhost:<port> to the allowed set.
        public_base_url: When provided, its origin (scheme://netloc) is added.
                         Covers the case where a reverse proxy exposes the
                         server under a different hostname/scheme.
        env_extra:      Value for FM_ALLOWED_ORIGINS override (for tests).
                        If None, reads os.environ["FM_ALLOWED_ORIGINS"] or "".
    """
    origins: set[str] = set()

    if server_port is not None:
        origins.add(f"http://127.0.0.1:{server_port}")
        origins.add(f"http://localhost:{server_port}")

    if public_base_url:
        parsed = urlparse(public_base_url)
        if parsed.scheme and parsed.netloc:
            origins.add(f"{parsed.scheme}://{parsed.netloc}")

    env_val = env_extra if env_extra is not None else os.getenv("FM_ALLOWED_ORIGINS", "")
    for raw in env_val.split(","):
        raw = raw.strip()
        if raw:
            origins.add(raw)

    return frozenset(origins)


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def is_origin_allowed(
    origin_header: str | None,
    allowed: Collection[str],
) -> bool:
    """
    Return True only if origin_header is in the allowed set.

    Rejects:
    - None   (Origin header absent; common for non-browser WebSocket clients
              and cross-origin redirect chains)
    - "null" (opaque origin; RFC 6454 §7.3; used in file:// and sandboxed
              iframes)
    - Anything not literally present in *allowed* (exact match, case-sensitive)
    """
    if origin_header is None:
        return False
    stripped = origin_header.strip()
    if stripped.lower() == "null":
        return False
    return stripped in allowed


def check_ws_origin(
    origin_header: str | None,
    allowed: Collection[str],
    *,
    context: str = "WS",
) -> bool:
    """
    Check the Origin header; return True if allowed.  Log rejection without
    leaking cookies or session tokens.

    Cookies are never in the Origin header, but we still truncate the logged
    value to 80 characters to prevent log injection.
    """
    if is_origin_allowed(origin_header, allowed):
        return True
    masked = (origin_header[:80] if origin_header else "<missing>")
    log.warning(
        "%s: rejected Origin=%r (not in allowlist; allowlist size=%d)",
        context,
        masked,
        len(list(allowed)),
    )
    return False


# ---------------------------------------------------------------------------
# Origin extraction from various request object types
# ---------------------------------------------------------------------------


def extract_origin(request: object) -> str | None:
    """
    Extract the Origin header value from various request object types.

    Handles:
    - dict with "Origin" or "origin" key (unit-test helpers pass plain dicts)
    - websockets.http11.Request (has .headers mapping, case-preserved keys)
    - Starlette WebSocket (has .headers mapping, lowercase-normalised keys)

    WHY normalise both cases: websockets preserves HTTP header capitalisation
    while Starlette lower-cases all header names; we support both so the same
    code path works in tests and production.
    """
    if isinstance(request, dict):
        return request.get("Origin") or request.get("origin") or None

    headers = getattr(request, "headers", None)
    if headers is None:
        return None

    # Try both capitalisation variants; first match wins.
    origin = headers.get("Origin") or headers.get("origin")
    return origin or None
