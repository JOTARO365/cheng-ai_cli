"""
Tests for floormon.irc.gateway — WS↔IRC gateway.

NOTE: 'websockets' package is NOT installed.
These tests verify the gateway's logic layer (session verification, channel
access, rate limiting, dept matching) without an actual WebSocket connection.
Integration tests that require a live WebSocket server are tagged BLOCKED-needs-websockets.

WSL networking mode: mirrored — real ircserv not started (fake IRC server used instead).

Tests:
  G1.  verify_session returns SessionUser for a valid cookie.
  G2.  verify_session returns None for an unknown cookie.
  G3.  verify_session returns None when no cookie is present.
  G4.  check_dept_access: IT staff can write to #it-ops.
  G5.  check_dept_access: HR dept_member cannot write to #it-ops.
  G6.  check_dept_access: HR dept_member can write to #it-help.
  G7.  check_dept_access: nobody can write to #alerts via gateway (bot-only).
  G8.  check_dept_access: unknown channel returns False.
  G9.  rate_limiter allows up to max_per_second messages then blocks.
  G10. rate_limiter refills over time.
  G11. Gateway can be instantiated without websockets installed.
  G12. Gateway.start() raises ImportError when websockets not installed.
  G13. DevStubVerifier requires FM_DEV_STUB_AUTH=1.
  G14. Gateway refuses sessions whose dept doesn't match channel (integration-level).
"""
from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from floormon.irc.gateway import (
    CHANNEL_ALLOWLIST,
    Gateway,
    _RateLimiter,
)
from floormon.irc.session import DevStubVerifier, SessionUser

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_ENV_FLAG = "FM_DEV_STUB_AUTH"


def _make_verifier(mapping: dict[str, SessionUser]) -> DevStubVerifier:
    """Create a DevStubVerifier with the flag set."""
    with patch.dict(os.environ, {_ENV_FLAG: "1"}):
        return DevStubVerifier(mapping)


def _it_staff_user() -> SessionUser:
    return SessionUser(
        user_id="u-it-01",
        role="it_staff",
        dept="it",
        session_id="sess-it-01",
    )


def _hr_member_user() -> SessionUser:
    return SessionUser(
        user_id="u-hr-01",
        role="dept_member",
        dept="hr",
        session_id="sess-hr-01",
    )


def _make_gateway(mapping: dict[str, SessionUser]) -> Gateway:
    verifier = _make_verifier(mapping)
    return Gateway(session_verifier=verifier)


# ---------------------------------------------------------------------------
# G1 — valid cookie returns SessionUser
# ---------------------------------------------------------------------------


def test_g1_valid_cookie_returns_user():
    user = _it_staff_user()
    gw = _make_gateway({"cookie-it": user})
    request = {"session_cookie": "cookie-it"}
    result = gw.verify_session(request)
    assert result is not None
    assert result.user_id == "u-it-01"
    assert result.role == "it_staff"
    assert result.dept == "it"


# ---------------------------------------------------------------------------
# G2 — unknown cookie returns None
# ---------------------------------------------------------------------------


def test_g2_unknown_cookie_returns_none():
    user = _it_staff_user()
    gw = _make_gateway({"cookie-it": user})
    request = {"session_cookie": "wrong-cookie"}
    assert gw.verify_session(request) is None


# ---------------------------------------------------------------------------
# G3 — missing cookie returns None
# ---------------------------------------------------------------------------


def test_g3_missing_cookie_returns_none():
    user = _it_staff_user()
    gw = _make_gateway({"cookie-it": user})
    request = {}   # no session_cookie key
    assert gw.verify_session(request) is None


# ---------------------------------------------------------------------------
# G4 — IT staff can write to #it-ops
# ---------------------------------------------------------------------------


def test_g4_it_staff_can_write_it_ops():
    gw = _make_gateway({})
    user = _it_staff_user()
    assert gw.check_dept_access(user, "#it-ops") is True


# ---------------------------------------------------------------------------
# G5 — HR member cannot write to #it-ops
# ---------------------------------------------------------------------------


def test_g5_hr_member_cannot_write_it_ops():
    gw = _make_gateway({})
    user = _hr_member_user()
    assert gw.check_dept_access(user, "#it-ops") is False


# ---------------------------------------------------------------------------
# G6 — HR member can write to #it-help
# ---------------------------------------------------------------------------


def test_g6_hr_member_can_write_it_help():
    gw = _make_gateway({})
    user = _hr_member_user()
    assert gw.check_dept_access(user, "#it-help") is True


# ---------------------------------------------------------------------------
# G7 — nobody can write to #alerts via gateway (bot-only +m channel)
# ---------------------------------------------------------------------------


def test_g7_nobody_can_write_alerts():
    gw = _make_gateway({})
    for user in [_it_staff_user(), _hr_member_user()]:
        assert gw.check_dept_access(user, "#alerts") is False, (
            f"{user.role} should not be able to write to #alerts"
        )


# ---------------------------------------------------------------------------
# G8 — unknown channel returns False
# ---------------------------------------------------------------------------


def test_g8_unknown_channel_returns_false():
    gw = _make_gateway({})
    user = _it_staff_user()
    assert gw.check_dept_access(user, "#nonexistent") is False
    assert gw.check_dept_access(user, "#room-99") is False


# ---------------------------------------------------------------------------
# G9 — rate limiter allows up to max_per_second then blocks
# ---------------------------------------------------------------------------


def test_g9_rate_limiter_blocks_after_limit():
    limiter = _RateLimiter(max_per_second=5)
    allowed = 0
    # Try 10 messages instantly.
    for _ in range(10):
        if limiter.allow():
            allowed += 1
    # Only the first 5 should be allowed.
    assert allowed == 5, f"Expected 5 allowed; got {allowed}"


# ---------------------------------------------------------------------------
# G10 — rate limiter refills over time
# ---------------------------------------------------------------------------


def test_g10_rate_limiter_refills():
    limiter = _RateLimiter(max_per_second=5)
    # Drain the limiter.
    for _ in range(5):
        limiter.allow()
    assert not limiter.allow(), "Should be exhausted"

    # Simulate 0.5 seconds passing — refill 2.5 tokens (floor = 2).
    limiter._last_check -= 0.5

    allowed = 0
    for _ in range(5):
        if limiter.allow():
            allowed += 1
    assert allowed >= 2, f"Expected at least 2 refilled; got {allowed}"
    assert allowed <= 3, f"Expected at most 3 refilled; got {allowed}"


# ---------------------------------------------------------------------------
# G11 — Gateway instantiates without websockets
# ---------------------------------------------------------------------------


def test_g11_gateway_instantiates_without_websockets():
    """Gateway can be imported and instantiated even without websockets."""
    gw = _make_gateway({})
    assert isinstance(gw, Gateway)


# ---------------------------------------------------------------------------
# G12 — Gateway.start() raises ImportError when websockets absent
# ---------------------------------------------------------------------------


def test_g12_start_raises_import_error_without_websockets():
    """Gateway.start() raises ImportError with a helpful message."""
    gw = _make_gateway({})
    # Patch websockets import to simulate it being absent.
    import builtins
    real_import = builtins.__import__

    def mock_import(name, *args, **kwargs):
        if name == "websockets":
            raise ImportError("No module named 'websockets'")
        return real_import(name, *args, **kwargs)

    with patch("builtins.__import__", side_effect=mock_import):
        with pytest.raises(ImportError, match="websockets"):
            asyncio.run(gw.start())


# ---------------------------------------------------------------------------
# G13 — DevStubVerifier requires FM_DEV_STUB_AUTH=1
# ---------------------------------------------------------------------------


def test_g13_stub_verifier_requires_flag():
    with patch.dict(os.environ, {}, clear=True):
        # Ensure the flag is not set.
        os.environ.pop(_ENV_FLAG, None)
        with pytest.raises(RuntimeError, match=_ENV_FLAG):
            DevStubVerifier({})


def test_g13b_stub_verifier_works_with_flag():
    with patch.dict(os.environ, {_ENV_FLAG: "1"}):
        verifier = DevStubVerifier({})
        assert verifier.verify({}) is None   # empty mapping → None


# ---------------------------------------------------------------------------
# G14 — Gateway refuses sessions whose dept doesn't match channel
# ---------------------------------------------------------------------------


def test_g14_dept_mismatch_refused():
    """
    Session with dept=hr cannot send to #it-ops.
    Session with dept=it can send to #it-ops.
    """
    hr_user = _hr_member_user()
    it_user = _it_staff_user()
    gw = _make_gateway({
        "cookie-hr": hr_user,
        "cookie-it": it_user,
    })

    # HR → #it-ops: refused
    assert gw.check_dept_access(hr_user, "#it-ops") is False

    # IT → #it-ops: allowed
    assert gw.check_dept_access(it_user, "#it-ops") is True

    # HR → #it-help: allowed
    assert gw.check_dept_access(hr_user, "#it-help") is True

    # IT → #it-help: allowed
    assert gw.check_dept_access(it_user, "#it-help") is True


# ---------------------------------------------------------------------------
# Integration stub test — _handle_client logic using mock websocket
# ---------------------------------------------------------------------------


def test_handle_client_rejects_unauthenticated():
    """Gateway refuses a WebSocket connection with no valid session."""
    gw = _make_gateway({})  # empty verifier — all cookies invalid

    # Mock websocket object with request (no session_cookie).
    mock_ws = AsyncMock()
    mock_ws.request = {}
    mock_ws.close = AsyncMock()

    async def _run():
        await gw._handle_client(mock_ws)

    asyncio.run(_run())

    mock_ws.close.assert_called_once()
    args = mock_ws.close.call_args
    # Should close with 1008 (policy violation)
    assert args[0][0] == 1008


def test_handle_client_rejects_no_channels():
    """
    Gateway refuses when the authenticated user has no writable channels.

    An 'owner' role user has #it-ops access, but #alerts is bot-only and
    #it-help is open.  Actually owner has #it-help + #it-ops → channels > 0.
    Use a custom allowlist with no open channels for this test.
    """
    with patch.dict(os.environ, {_ENV_FLAG: "1"}):
        verifier = DevStubVerifier({
            "cookie-nobody": SessionUser(
                user_id="u-nobody",
                role="guest",
                dept=None,
                session_id="sess-nobody",
            )
        })
    # Custom allowlist: only #it-ops for IT roles, no open channels.
    custom_allowlist = {"#it-ops": {"owner", "it_admin", "it_staff"}}
    gw = Gateway(
        session_verifier=verifier,
        channel_allowlist=custom_allowlist,
    )

    mock_ws = AsyncMock()
    mock_ws.request = {"session_cookie": "cookie-nobody"}
    mock_ws.close = AsyncMock()

    async def _run():
        await gw._handle_client(mock_ws)

    asyncio.run(_run())

    mock_ws.close.assert_called_once()
    args = mock_ws.close.call_args
    assert args[0][0] == 1008


# ---------------------------------------------------------------------------
# Origin check tests (AF §5.5, §2.1) — fail-first
#
# These use mock websocket objects so no real server is needed.  The Origin
# value is supplied via websocket.request (dict or dict-with-Origin key).
# Fail-first: written before origin check is added to gateway.py; each test
# must FAIL on the unmodified gateway and PASS once the check is in place.
# ---------------------------------------------------------------------------


def _make_gw_with_origins(allowed_origins, mapping=None):
    """Return a Gateway pre-configured with an explicit allowed_origins set."""
    from floormon.irc.gateway import Gateway
    verifier = _make_verifier(mapping or {"valid-cookie": _it_staff_user()})
    return Gateway(session_verifier=verifier, allowed_origins=allowed_origins)


def test_origin_allowed_accepted():
    """
    WS with a matching Origin + valid session → not closed by origin check.

    After origin check passes, the session check also passes (valid cookie).
    The mock has no IRC server, so connect() will be attempted and fail —
    we just verify close() is NOT called with 1008 immediately on origin.

    WHY: confirm the happy path does not reject legitimate origins.
    """
    gw = _make_gw_with_origins(frozenset({"http://127.0.0.1:8765"}))

    mock_ws = AsyncMock()
    # Request with valid cookie AND matching Origin.
    mock_ws.request = {
        "session_cookie": "valid-cookie",
        "Origin": "http://127.0.0.1:8765",
    }
    # close() must not be called with 1008 for origin rejection.
    # (It may be called later for IRC failure, but that's a different code.)
    close_calls_before: list = []

    async def _run():
        # Patch IRC connect to avoid real network call.
        from unittest.mock import patch as _patch
        with _patch(
            "floormon.irc.gateway._IRCSession.connect",
            new_callable=AsyncMock,
        ) as mock_connect:
            mock_connect.side_effect = ConnectionError("no IRC")
            await gw._handle_client(mock_ws)

    asyncio.run(_run())

    # If close was called, it must NOT be code 1008 for origin rejection.
    # (It is called with 1011 when IRC is unavailable — that's acceptable.)
    for call in mock_ws.close.call_args_list:
        code = call[0][0] if call[0] else None
        assert code != 1008, (
            "Origin check rejected a valid origin — expected it to pass"
        )


def test_origin_missing_rejected_before_irc():
    """
    No Origin key in request dict → gateway closes 1008, no IRC connection.

    WHY: a missing Origin should be rejected before any session work or IRC
    connection is opened (fail-closed, AF §5.5).
    """
    from floormon.irc.gateway import Gateway
    verifier = _make_verifier({"valid-cookie": _it_staff_user()})
    gw = Gateway(
        session_verifier=verifier,
        allowed_origins=frozenset({"http://127.0.0.1:8765"}),
    )

    mock_ws = AsyncMock()
    # Request has session but NO Origin.
    mock_ws.request = {"session_cookie": "valid-cookie"}
    mock_ws.close = AsyncMock()

    connect_called = []

    async def _run():
        from unittest.mock import patch as _patch
        with _patch(
            "floormon.irc.gateway._IRCSession.connect",
            new_callable=AsyncMock,
        ) as mock_connect:
            mock_connect.side_effect = lambda: connect_called.append(True)
            await gw._handle_client(mock_ws)

    asyncio.run(_run())

    mock_ws.close.assert_called_once()
    assert mock_ws.close.call_args[0][0] == 1008, (
        "Missing Origin must close with 1008"
    )
    assert not connect_called, "IRC connect must not be called for missing Origin"


def test_origin_null_rejected():
    """Origin: null (opaque) → closed 1008."""
    gw = _make_gw_with_origins(frozenset({"http://127.0.0.1:8765"}))

    mock_ws = AsyncMock()
    mock_ws.request = {
        "session_cookie": "valid-cookie",
        "Origin": "null",
    }
    mock_ws.close = AsyncMock()

    asyncio.run(gw._handle_client(mock_ws))

    mock_ws.close.assert_called_once()
    assert mock_ws.close.call_args[0][0] == 1008, (
        "Origin 'null' must close with 1008"
    )


def test_origin_foreign_rejected_even_with_valid_session():
    """
    Foreign Origin + valid session cookie → closed 1008.

    WHY: a cross-origin page could carry the user's real cookie to the WS
    upgrade if the origin check is omitted.
    """
    gw = _make_gw_with_origins(frozenset({"http://127.0.0.1:8765"}))

    mock_ws = AsyncMock()
    mock_ws.request = {
        "session_cookie": "valid-cookie",
        "Origin": "https://evil.example.com",
    }
    mock_ws.close = AsyncMock()

    asyncio.run(gw._handle_client(mock_ws))

    mock_ws.close.assert_called_once()
    assert mock_ws.close.call_args[0][0] == 1008, (
        "Foreign Origin must close with 1008 even with valid session"
    )


def test_origin_lookalike_rejected():
    """http://127.0.0.1.evil.com:<port> must not match http://127.0.0.1:<port>."""
    gw = _make_gw_with_origins(frozenset({"http://127.0.0.1:8765"}))

    mock_ws = AsyncMock()
    mock_ws.request = {
        "session_cookie": "valid-cookie",
        "Origin": "http://127.0.0.1.evil.com:8765",
    }
    mock_ws.close = AsyncMock()

    asyncio.run(gw._handle_client(mock_ws))

    mock_ws.close.assert_called_once()
    assert mock_ws.close.call_args[0][0] == 1008, (
        "Lookalike origin must not match the allowlist"
    )


def test_origin_wrong_port_rejected():
    """http://127.0.0.1:9999 must not match http://127.0.0.1:8765."""
    gw = _make_gw_with_origins(frozenset({"http://127.0.0.1:8765"}))

    mock_ws = AsyncMock()
    mock_ws.request = {
        "session_cookie": "valid-cookie",
        "Origin": "http://127.0.0.1:9999",
    }
    mock_ws.close = AsyncMock()

    asyncio.run(gw._handle_client(mock_ws))

    mock_ws.close.assert_called_once()
    assert mock_ws.close.call_args[0][0] == 1008, (
        "Wrong port in Origin must be rejected"
    )


def test_origin_fm_allowed_origins_env_honoured(monkeypatch):
    """FM_ALLOWED_ORIGINS custom origin in env is accepted (via build)."""
    import os
    from floormon.origin import build_allowed_origins

    monkeypatch.setenv("FM_ALLOWED_ORIGINS", "https://cheng.example.com")
    ao = build_allowed_origins(server_port=8765)
    assert "https://cheng.example.com" in ao

    gw = _make_gw_with_origins(ao)
    mock_ws = AsyncMock()
    mock_ws.request = {
        "session_cookie": "valid-cookie",
        "Origin": "https://cheng.example.com",
    }
    mock_ws.close = AsyncMock()

    async def _run():
        from unittest.mock import patch as _patch
        with _patch(
            "floormon.irc.gateway._IRCSession.connect",
            new_callable=AsyncMock,
        ) as mock_connect:
            mock_connect.side_effect = ConnectionError("no IRC")
            await gw._handle_client(mock_ws)

    asyncio.run(_run())

    # Must NOT close with 1008 (origin was allowed).
    for call in mock_ws.close.call_args_list:
        code = call[0][0] if call[0] else None
        assert code != 1008, "FM_ALLOWED_ORIGINS custom origin was wrongly rejected"
