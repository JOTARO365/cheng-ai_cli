"""floormon/server/auth.py — SessionVerifier interface and dev stub (AF §5.9, T-07).

The REAL verifier is T-42.  This module defines the Protocol so the server can
type-check against it now, and provides a stub activated only when the env flag
FM_DEV_STUB_AUTH=1 is set.

WHY env flag not code path: the stub MUST NOT ship to production.  Requiring an
explicit env flag makes it impossible to accidentally enable in prod (the flag is
never set in production compose files).
"""
from __future__ import annotations

import os
from typing import Any, Protocol, runtime_checkable

from starlette.requests import Request


@runtime_checkable
class SessionVerifier(Protocol):
    """Structural typing interface for session verification (AF §5.9, freeze A-21).

    verify(request) → {user_id, role, dept, session_id} | None
    Returns None if the request carries no valid session.
    """

    def verify(self, request: Request) -> dict[str, str] | None:
        ...


class _StubVerifier:
    """Dev-only stub — enabled by FM_DEV_STUB_AUTH=1.

    Returns a fixed admin session so tests can exercise the WS hub without a
    real Google/session backend.  NEVER set FM_DEV_STUB_AUTH in production.

    WHY no locality check here: locality is enforced at the call sites:
      - it_admin HTTP routes: _guard_it_admin_local() in api_v1.py (FX-83)
      - mock HTTP routes: _guard_mock_local() in api_v1.py (FX-83)
      - WS endpoint: pre-accept check in app.py (FX-83)
      - SIWC route: _is_direct_local_browser() in api_v1.py (pre-FX-83)
    Adding locality here would break the SIWC tests which call inject_verifier
    with this stub and expect auth to PASS so the SIWC "local_only" error can
    surface from the route-level check (not from auth).
    """

    def verify(self, request: Request) -> dict[str, str]:
        return {
            "user_id": "stub-user",
            "role": "admin",
            "dept": "IT",
            "session_id": "stub-session-00",
        }


class _NullVerifier:
    """Rejects all requests (default when no real verifier is wired)."""

    def verify(self, request: Request) -> None:
        return None


def dev_stub_enabled() -> bool:
    """Return True only when FM_DEV_STUB_AUTH is exactly the string '1'.

    WHY exact match: truthy check ('0', 'false', 'true', '1 ') would all enable
    the stub unintentionally.  Only '1' is an explicit opt-in.  Used by auth.py,
    run.py, and floormon/irc/session.py so a single definition controls all three.
    """
    return os.getenv("FM_DEV_STUB_AUTH") == "1"


def get_verifier() -> SessionVerifier:
    """Return the appropriate verifier based on runtime flags.

    Callers should call this once at startup and store the result; do not call
    per-request (the env flag is read at startup, not per-request).
    """
    if dev_stub_enabled():
        return _StubVerifier()  # type: ignore[return-value]
    return _NullVerifier()  # type: ignore[return-value]


def inject_verifier(v: Any) -> None:
    """Override the global verifier (for testing only).

    Call before create_app(); the app reads _CURRENT_VERIFIER at construction.
    """
    global _CURRENT_VERIFIER
    _CURRENT_VERIFIER = v


_CURRENT_VERIFIER: SessionVerifier = get_verifier()
