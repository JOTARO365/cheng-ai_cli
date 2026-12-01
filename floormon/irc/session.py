"""
Session verification interface for the CHENG IRC gateway.

FROZEN interface (AUDIT A-21): `SessionVerifier.verify(request)`.

The real implementation belongs to T-42 and reads fm_session/fm_user from the
database.  Until T-42 is merged the gateway and server use the dev stub,
enabled only when the environment flag FM_DEV_STUB_AUTH=1 is set.

The stub MUST NOT be used in production: gateway.main() accepts it only on a
loopback host.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from floormon.server.auth import dev_stub_enabled

__all__ = ["SessionUser", "SessionVerifier", "DevStubVerifier"]


@dataclass(frozen=True)
class SessionUser:
    """Authenticated user returned by SessionVerifier."""

    user_id: str
    role: str       # owner | it_admin | it_staff | dept_member | guest
    dept: str | None
    session_id: str
    name: str = ""  # display name shown in chat; empty = show the IRC nick


@runtime_checkable
class SessionVerifier(Protocol):
    """
    Verifies an HTTP request's session cookie and returns the caller's identity.

    verify(request) -> SessionUser | None

    - Returns SessionUser if the session is active, unexpired, and not revoked.
    - Returns None for any failure (bad cookie, expired, unknown session).
    - Implementors read fm_session/fm_user; callers (gateway, server) must not
      read those tables directly.
    """

    def verify(self, request: Any) -> SessionUser | None:
        """Return SessionUser or None."""
        ...


class DevStubVerifier:
    """
    Development/test stub for SessionVerifier.

    Enabled only when FM_DEV_STUB_AUTH=1.  Returns pre-configured users
    keyed by their session cookie value.

    Usage in tests::

        stub = DevStubVerifier({
            "cookie-it-staff": SessionUser("u1", "it_staff", "it", "s1"),
            "cookie-hr-member": SessionUser("u2", "dept_member", "hr", "s2"),
        })
        gateway = Gateway(session_verifier=stub, ...)

    Never allow this in production; see gateway.main() for the local-only rule.
    """

    _STUB_FLAG = "FM_DEV_STUB_AUTH"

    def __init__(self, mapping: dict[str, SessionUser]) -> None:
        if not dev_stub_enabled():
            raise RuntimeError(
                f"DevStubVerifier requires {self._STUB_FLAG}=1 in environment. "
                "Never use this in production."
            )
        self._map: dict[str, SessionUser] = mapping

    def verify(self, request: Any) -> SessionUser | None:
        """
        Look up the session by cookie.

        *request* may be:
        - a plain dict with key "session_cookie" (test helpers pass raw dicts),
        - a websockets.http11.Request (has .headers, no .cookies attribute), or
        - an ASGI/starlette Request object (has a .cookies dict).

        The first branch to match wins; dict is checked before header objects
        because a dict never has .headers.
        """
        cookie: str | None = None

        if isinstance(request, dict):
            cookie = request.get("session_cookie")
        elif hasattr(request, "headers"):
            # websockets.http11.Request (and compatible HTTP objects): cookies
            # are in the Cookie header as "name=value; name2=value2".
            raw_cookie = request.headers.get("Cookie", "")
            for part in raw_cookie.split(";"):
                part = part.strip()
                if "=" in part:
                    name, _, value = part.partition("=")
                    if name.strip() == "fm_session":
                        cookie = value.strip()
                        break
        else:
            # Minimal compatibility with ASGI/starlette Request objects.
            cookies = getattr(request, "cookies", {})
            cookie = cookies.get("fm_session")

        if cookie is None:
            return None
        return self._map.get(cookie)
