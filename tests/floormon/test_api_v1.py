"""tests/floormon/test_api_v1.py — API v1 route tests (T-09c).

Covers:
  - Envelope shape: v, source, data present on success; v, error on failure
  - Live routes: /api/v1/status, /api/v1/incidents
  - Mock routes: enabled by FM_MOCK_API=1; return 404 when disabled
  - Origin check on write routes (POST/PATCH/DELETE): missing/invalid → 403
  - Mock non-loopback start: run.py refuses FM_MOCK_API=1 on non-loopback host
  - Approvals decision: recorded in memory, never triggers real actions

No real DB, no real network.  All tests run in-process.
"""
from __future__ import annotations

import os
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from floormon.server.api_v1 import create_router
from floormon.server.app import create_app
from floormon.server.mock_api import MockStore


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------

class _AlwaysAuth:
    def verify(self, request: Any) -> dict:
        return {"user_id": "t", "role": "admin", "dept": "IT", "session_id": "s"}


class _EmptyStore:
    def list_device_statuses(self) -> list:
        return []

    def list_incidents(self, status: str | None = None, limit: int = 50) -> list:
        return []


LOOPBACK_ORIGIN = "http://127.0.0.1:8765"
ALLOWED = frozenset({LOOPBACK_ORIGIN})


def _make_app(mock_enabled_flag: bool = False, store: Any = None):
    """Create a FastAPI app (not a client) so env is set during requests."""
    if mock_enabled_flag:
        os.environ["FM_MOCK_API"] = "1"
    else:
        os.environ.pop("FM_MOCK_API", None)
    return create_app(
        store=store or _EmptyStore(),
        verifier=_AlwaysAuth(),
        allowed_origins=ALLOWED,
    )


def _make_client(mock_enabled: bool = False, store: Any = None) -> TestClient:
    """Create a TestClient with optional mock API enabled.

    WHY not use patch.dict as a context: the context exits before HTTP requests
    run, so mock_enabled() inside the router reads the wrong env.  We set/unset
    the env var directly and restore it after the test.
    """
    app = _make_app(mock_enabled_flag=mock_enabled, store=store)
    return TestClient(app)


def _fresh_mock_store() -> MockStore:
    return MockStore()


# ---------------------------------------------------------------------------
# 1. Live routes — always available, no FM_MOCK_API needed
# ---------------------------------------------------------------------------

class TestLiveStatus:
    def test_status_envelope(self) -> None:
        """GET /api/v1/status returns {v:1, source:"live", data:{statuses:[]}}."""
        client = _make_client()
        resp = client.get("/api/v1/status")
        assert resp.status_code == 200
        body = resp.json()
        assert body["v"] == 1
        assert body["source"] == "live"
        assert "statuses" in body["data"]

    def test_status_empty_when_no_store(self) -> None:
        client = _make_client()
        resp = client.get("/api/v1/status")
        assert resp.json()["data"]["statuses"] == []

    def test_status_with_store_data(self) -> None:
        from dataclasses import dataclass
        from datetime import datetime, timezone

        @dataclass
        class _DS:
            device_id: str
            status: str
            since: datetime

        class _StoreWithData:
            def list_device_statuses(self) -> list:
                return [_DS("sw-core", "down", datetime(2026, 11, 29, 7, 41, 12, tzinfo=timezone.utc))]

            def list_incidents(self, status: str | None = None, limit: int = 50) -> list:
                return []

        client = _make_client(store=_StoreWithData())
        body = client.get("/api/v1/status").json()
        statuses = body["data"]["statuses"]
        assert len(statuses) == 1
        assert statuses[0]["device_id"] == "sw-core"
        assert statuses[0]["status"] == "down"


class TestLiveIncidents:
    def test_incidents_envelope(self) -> None:
        client = _make_client()
        resp = client.get("/api/v1/incidents")
        assert resp.status_code == 200
        body = resp.json()
        assert body["v"] == 1
        assert body["source"] == "live"
        assert "incidents" in body["data"]

    def test_incidents_empty(self) -> None:
        client = _make_client()
        assert client.get("/api/v1/incidents").json()["data"]["incidents"] == []


# ---------------------------------------------------------------------------
# 2. Mock disabled — routes return 404
# ---------------------------------------------------------------------------

class TestMockDisabled:
    @pytest.mark.parametrize("path", [
        "/api/v1/users",
        "/api/v1/departments",
        "/api/v1/roles",
        "/api/v1/devices",
        "/api/v1/approvals",
        "/api/v1/chat",
        "/api/v1/workorders",
        "/api/v1/tickets",
        "/api/v1/filedoctor/reports",
        "/api/v1/audit/diff",
        "/api/v1/backups",
        "/api/v1/certs",
        "/api/v1/kb",
        "/api/v1/alert-channels",
        "/api/v1/llm-policy",
        "/api/v1/connectors",
        "/api/v1/auditlog",
    ])
    def test_mock_route_returns_404_when_disabled(self, path: str) -> None:
        """When FM_MOCK_API is not set, mock routes return 404."""
        # _make_client(mock_enabled=False) pops FM_MOCK_API so the router
        # returns 404 on all mock routes.
        client = _make_client(mock_enabled=False)
        resp = client.get(path)
        assert resp.status_code == 404, f"{path} should be 404 when mock is disabled"


# ---------------------------------------------------------------------------
# 3. Mock enabled — basic read routes
# ---------------------------------------------------------------------------

class TestMockEnabled:
    def test_users_list(self) -> None:
        client = _make_client(mock_enabled=True)
        body = client.get("/api/v1/users").json()
        assert body["v"] == 1
        assert body["source"] == "mock"
        users = body["data"]["users"]
        assert len(users) > 0
        assert all("id" in u and "name" in u for u in users)

    def test_departments_list(self) -> None:
        client = _make_client(mock_enabled=True)
        body = client.get("/api/v1/departments").json()
        assert body["source"] == "mock"
        assert len(body["data"]["departments"]) > 0

    def test_approvals_list(self) -> None:
        client = _make_client(mock_enabled=True)
        body = client.get("/api/v1/approvals").json()
        assert body["source"] == "mock"
        assert isinstance(body["data"]["approvals"], list)

    def test_chat_list(self) -> None:
        client = _make_client(mock_enabled=True)
        body = client.get("/api/v1/chat").json()
        assert body["source"] == "mock"
        assert isinstance(body["data"]["messages"], list)


# ---------------------------------------------------------------------------
# 4. Mock write routes — Origin check
# ---------------------------------------------------------------------------

class TestWriteOriginCheck:
    """Write routes (POST/PATCH/DELETE) must reject missing/wrong Origin."""

    def _write_client(self) -> TestClient:
        return _make_client(mock_enabled=True)

    def test_post_user_no_origin_is_403(self) -> None:
        client = self._write_client()
        resp = client.post("/api/v1/users",
                           json={"name": "X", "email": "x@x.com", "dept": "IT", "role": "staff"},
                           headers={})  # no Origin
        assert resp.status_code == 403

    def test_post_user_wrong_origin_is_403(self) -> None:
        client = self._write_client()
        resp = client.post("/api/v1/users",
                           json={"name": "X", "email": "x@x.com", "dept": "IT", "role": "staff"},
                           headers={"Origin": "http://evil.example.com"})
        assert resp.status_code == 403

    def test_post_user_allowed_origin_succeeds(self) -> None:
        client = self._write_client()
        resp = client.post("/api/v1/users",
                           json={"name": "ทดสอบ", "email": "test@example.com", "dept": "IT", "role": "staff"},
                           headers={"Origin": LOOPBACK_ORIGIN})
        assert resp.status_code == 201
        body = resp.json()
        assert body["source"] == "mock"
        assert "user" in body["data"]
        assert body["data"]["user"]["name"] == "ทดสอบ"

    def test_delete_user_allowed_origin(self) -> None:
        client = self._write_client()
        # First get a user id.
        users = client.get("/api/v1/users").json()["data"]["users"]
        uid = users[0]["id"]
        resp = client.delete(f"/api/v1/users/{uid}",
                             headers={"Origin": LOOPBACK_ORIGIN})
        assert resp.status_code == 200
        assert resp.json()["data"]["deleted"] is True

    def test_delete_missing_user_404(self) -> None:
        client = self._write_client()
        resp = client.delete("/api/v1/users/no-such-user",
                             headers={"Origin": LOOPBACK_ORIGIN})
        assert resp.status_code == 404

    def test_workorder_patch_allowed(self) -> None:
        client = self._write_client()
        resp = client.patch("/api/v1/workorders/WO-001",
                            json={"status": "กำลังทำ"},
                            headers={"Origin": LOOPBACK_ORIGIN})
        assert resp.status_code == 200
        assert resp.json()["data"]["updated"] is True

    def test_workorder_patch_no_origin_403(self) -> None:
        client = self._write_client()
        resp = client.patch("/api/v1/workorders/WO-001",
                            json={"status": "กำลังทำ"})
        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# 5. Approvals decision — stored in memory, never real action
# ---------------------------------------------------------------------------

class TestApprovalsDecision:
    def test_decision_approved_recorded(self) -> None:
        client = _make_client(mock_enabled=True)
        appr_id = client.get("/api/v1/approvals").json()["data"]["approvals"][0]["id"]
        resp = client.post(f"/api/v1/approvals/{appr_id}/decision",
                           json={"decision": "approved"},
                           headers={"Origin": LOOPBACK_ORIGIN})
        assert resp.status_code == 200
        body = resp.json()
        assert body["data"]["recorded"] is True
        assert body["data"]["decision"] == "approved"

    def test_decision_rejected_recorded(self) -> None:
        client = _make_client(mock_enabled=True)
        appr_id = client.get("/api/v1/approvals").json()["data"]["approvals"][0]["id"]
        resp = client.post(f"/api/v1/approvals/{appr_id}/decision",
                           json={"decision": "rejected"},
                           headers={"Origin": LOOPBACK_ORIGIN})
        assert resp.status_code == 200
        assert resp.json()["data"]["decision"] == "rejected"

    def test_invalid_decision_400(self) -> None:
        client = _make_client(mock_enabled=True)
        appr_id = client.get("/api/v1/approvals").json()["data"]["approvals"][0]["id"]
        resp = client.post(f"/api/v1/approvals/{appr_id}/decision",
                           json={"decision": "maybe"},
                           headers={"Origin": LOOPBACK_ORIGIN})
        assert resp.status_code == 400

    def test_decision_no_origin_403(self) -> None:
        client = _make_client(mock_enabled=True)
        appr_id = client.get("/api/v1/approvals").json()["data"]["approvals"][0]["id"]
        resp = client.post(f"/api/v1/approvals/{appr_id}/decision",
                           json={"decision": "approved"})
        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# 6. Mock non-loopback start refusal
# ---------------------------------------------------------------------------

class TestMockNonLoopbackRefusal:
    def test_refuses_non_loopback_with_mock(self) -> None:
        """run.py main() raises SystemExit when FM_MOCK_API=1 on non-loopback."""
        from floormon.server.run import main as run_main
        import sys

        env_patch = {
            "FM_MOCK_API": "1",
            "FM_SERVER_HOST": "0.0.0.0",
            "FM_SERVER_PORT": "19999",
        }
        with patch.dict(os.environ, env_patch):
            with pytest.raises(SystemExit) as exc_info:
                run_main()
        assert exc_info.value.code != 0 or isinstance(exc_info.value.code, str)
        assert "non-loopback" in str(exc_info.value.code).lower() or \
               "FM_MOCK_API" in str(exc_info.value.code)


# ---------------------------------------------------------------------------
# 7. Add user then list — round trip
# ---------------------------------------------------------------------------

class TestUserRoundTrip:
    def test_add_then_list(self) -> None:
        client = _make_client(mock_enabled=True)
        before = len(client.get("/api/v1/users").json()["data"]["users"])
        client.post("/api/v1/users",
                    json={"name": "ใหม่", "email": "new@x.com", "dept": "IT", "role": "staff"},
                    headers={"Origin": LOOPBACK_ORIGIN})
        after = client.get("/api/v1/users").json()["data"]["users"]
        assert len(after) == before + 1
        names = [u["name"] for u in after]
        assert "ใหม่" in names

    def test_add_missing_field_400(self) -> None:
        client = _make_client(mock_enabled=True)
        resp = client.post("/api/v1/users",
                           json={"name": "X"},  # missing email/dept/role
                           headers={"Origin": LOOPBACK_ORIGIN})
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# FX-87 — session on writes, one error envelope, non-object bodies
# ---------------------------------------------------------------------------

_MOCK_WRITES = [
    ("POST", "/api/v1/users"),
    ("DELETE", "/api/v1/users/u1"),
    ("POST", "/api/v1/approvals/a1/decision"),
    ("POST", "/api/v1/chat"),
    ("PATCH", "/api/v1/workorders/w1"),
]
_BODY_WRITES = [w for w in _MOCK_WRITES if w[0] != "DELETE"]
_AI_BODY_WRITES = ["/api/v1/ai/provider", "/api/v1/ai/provider/test",
                   "/api/v1/ai/claude/login/finish"]
_ORIGIN = {"Origin": LOOPBACK_ORIGIN}


def _assert_envelope(resp: Any, status: int, code: str) -> None:
    assert resp.status_code == status, resp.text
    body = resp.json()
    assert body["v"] == 1 and "detail" not in body
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["msg"], str) and body["error"]["msg"]


@pytest.fixture
def mock_api(monkeypatch):
    monkeypatch.setenv("FM_MOCK_API", "1")


class TestWriteSession:
    @pytest.mark.parametrize("method,path", _MOCK_WRITES)
    def test_write_without_session_is_401(self, mock_api, method, path) -> None:
        from floormon.server.auth import _NullVerifier
        app = create_app(store=_EmptyStore(), verifier=_NullVerifier(), allowed_origins=ALLOWED)
        resp = TestClient(app).request(method, path, json={}, headers=_ORIGIN)
        _assert_envelope(resp, 401, "unauthorized")

    def test_refused_write_changes_nothing(self, mock_api) -> None:
        from floormon.server.auth import _NullVerifier
        reader = _make_client(mock_enabled=True)
        before = reader.get("/api/v1/users").json()["data"]["users"]
        app = create_app(store=_EmptyStore(), verifier=_NullVerifier(), allowed_origins=ALLOWED)
        TestClient(app).post("/api/v1/users", headers=_ORIGIN,
                             json={"name": "n", "email": "e", "dept": "d", "role": "r"})
        assert reader.get("/api/v1/users").json()["data"]["users"] == before


class TestErrorEnvelope:
    def test_bad_origin(self) -> None:
        client = _make_client(mock_enabled=True)
        resp = client.post("/api/v1/users", json={}, headers={"Origin": "http://evil.example"})
        _assert_envelope(resp, 403, "forbidden")

    def test_mock_disabled(self) -> None:
        client = _make_client(mock_enabled=False)
        _assert_envelope(client.get("/api/v1/users"), 404, "not_implemented")
        _assert_envelope(client.post("/api/v1/chat", json={}, headers=_ORIGIN),
                         404, "not_implemented")

    def test_not_it_admin(self, monkeypatch) -> None:
        from floormon.server import auth

        class _Staff:
            def verify(self, request: Any) -> dict:
                return {"user_id": "s", "role": "staff", "dept": "IT", "session_id": "s"}

        monkeypatch.setattr(auth, "_CURRENT_VERIFIER", _Staff())
        _assert_envelope(_make_client().get("/api/v1/ai/providers"), 403, "forbidden")

    def test_unknown_path_and_method(self) -> None:
        client = _make_client()
        _assert_envelope(client.get("/api/v1/nope"), 404, "not_found")
        resp = client.post("/api/v1/status")
        _assert_envelope(resp, 405, "method_not_allowed")
        assert "GET" in resp.headers["allow"]

    def test_request_validation(self) -> None:
        from fastapi import FastAPI
        from floormon.server.api_v1 import install_error_envelope
        app = FastAPI()
        install_error_envelope(app)

        @app.get("/n")
        async def number(n: int) -> int:
            return n

        _assert_envelope(TestClient(app).get("/n?n=x"), 422, "invalid")


class TestNonObjectBody:
    @pytest.mark.parametrize("method,path", _BODY_WRITES)
    @pytest.mark.parametrize("raw", ["[1]", '"x"', "7", "null", "{oops"])
    def test_mock_writes(self, mock_api, method, path, raw) -> None:
        client = _make_client(mock_enabled=True)
        resp = client.request(method, path, content=raw,
                              headers={**_ORIGIN, "Content-Type": "application/json"})
        _assert_envelope(resp, 400, "bad_request")

    @pytest.mark.parametrize("path", _AI_BODY_WRITES)
    @pytest.mark.parametrize("raw", ["[1]", '"x"', "null"])
    def test_ai_writes(self, monkeypatch, path, raw) -> None:
        from floormon.server import auth
        monkeypatch.setattr(auth, "_CURRENT_VERIFIER", _AlwaysAuth())
        resp = _make_client().post(path, content=raw,
                                   headers={**_ORIGIN, "Content-Type": "application/json"})
        _assert_envelope(resp, 400, "bad_request")

    @pytest.mark.parametrize("path,body", [
        ("/api/v1/ai/provider", {"id": {}}),
        ("/api/v1/ai/provider", {"id": "ollama", "base_url": 5}),
        ("/api/v1/ai/provider/test", {"id": []}),
        ("/api/v1/ai/claude/login/finish", {"code": 5}),
    ])
    def test_ai_text_fields(self, monkeypatch, path, body) -> None:
        from floormon.server import auth
        monkeypatch.setattr(auth, "_CURRENT_VERIFIER", _AlwaysAuth())
        resp = _make_client().post(path, json=body, headers=_ORIGIN)
        _assert_envelope(resp, 400, "bad_request")
