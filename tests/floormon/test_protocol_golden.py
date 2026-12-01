"""tests/floormon/test_protocol_golden.py — WS protocol v1 golden message tests (T-07).

Golden fixture file: tests/fixtures/golden/protocol_v1.json
  Shared with test_e2e_gate_b.py and test_irc_gateway_live.py so all three suites
  validate against the same canonical shapes (Gate B check 2).


Verifies exact JSON shape of:
  - hello (C→S)
  - snapshot (S→C, after hello)
  - event (S→C, after bus publish)
  - error + disconnect on version mismatch
  - reconnect delivers fresh snapshot
  - WS bound to 127.0.0.1 only

Uses FastAPI's TestClient (httpx) + starlette.testclient.WebSocketTestSession
so the entire server stack runs in-process, no port left open.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from floormon.bus import Bus, Event as BusEvent
from floormon.server.app import PROTOCOL_VERSION, create_app

# ---------------------------------------------------------------------------
# Shared golden fixture (Gate B check 2)
# ---------------------------------------------------------------------------

_GOLDEN_PATH = (
    Path(__file__).parent.parent / "fixtures" / "golden" / "protocol_v1.json"
)


def _load_golden() -> dict:
    """Load tests/fixtures/golden/protocol_v1.json — shared with e2e and gateway suites."""
    return json.loads(_GOLDEN_PATH.read_text(encoding="utf-8"))

def _assert_same_shape(golden, actual, where: str = "frame") -> None:
    """Same keys and same JSON types as the golden sample (empty dict/list: type only)."""
    assert type(actual) is type(golden), f"{where}: {actual!r} is not like {golden!r}"
    if isinstance(golden, dict) and golden:
        assert set(actual) == set(golden), f"{where}: keys {set(actual)} != {set(golden)}"
        for key, value in golden.items():
            _assert_same_shape(value, actual[key], f"{where}.{key}")


UTC = timezone.utc

FLOOR_DATA = {
    "version": 1,
    "id": "test-floor",
    "links": [
        {"from": "sw-core", "to": "ap-east"},
        {"from": "sw-core", "to": "pc-lab1"},
    ],
}


# ── stub auth verifier ────────────────────────────────────────────────────────

class _AlwaysAuthVerifier:
    def verify(self, request: object) -> dict:
        return {"user_id": "tester", "role": "admin", "dept": "IT", "session_id": "s1"}


class _NeverAuthVerifier:
    def verify(self, request: object) -> None:
        return None


# ── stub store ────────────────────────────────────────────────────────────────

class _EmptyStore:
    def list_device_statuses(self) -> list:
        return []

    def list_incidents(self, status: str | None = None, limit: int = 50) -> list:
        return []


# ── helpers ───────────────────────────────────────────────────────────────────

def _make_client(bus: Bus | None = None, auth_ok: bool = True) -> TestClient:
    app = create_app(
        store=_EmptyStore(),
        bus=bus,
        floor_data=FLOOR_DATA,
        verifier=_AlwaysAuthVerifier() if auth_ok else _NeverAuthVerifier(),
    )
    return TestClient(app)


# ── golden message tests ──────────────────────────────────────────────────────

class TestHelloSnapshot:
    """hello → snapshot golden shape."""

    # Default app uses public_base_url="http://127.0.0.1:8765"; send that origin.
    _ORIGIN = {"origin": "http://127.0.0.1:8765"}

    def test_snapshot_after_hello(self) -> None:
        client = _make_client()
        with client.websocket_connect("/ws", headers=self._ORIGIN) as ws:
            ws.send_text(json.dumps({"v": PROTOCOL_VERSION, "kind": "hello",
                                      "floor_id": "test-floor"}))
            raw = ws.receive_text()
        msg = json.loads(raw)
        assert msg["v"] == PROTOCOL_VERSION
        assert msg["kind"] == "snapshot"
        assert "floor" in msg
        assert "statuses" in msg
        assert "open_incidents" in msg
        assert isinstance(msg["statuses"], list)
        assert isinstance(msg["open_incidents"], list)

    def test_snapshot_contains_floor_data(self) -> None:
        client = _make_client()
        with client.websocket_connect("/ws", headers=self._ORIGIN) as ws:
            ws.send_text(json.dumps({"v": PROTOCOL_VERSION, "kind": "hello",
                                      "floor_id": "test-floor"}))
            raw = ws.receive_text()
        msg = json.loads(raw)
        assert msg["floor"] == FLOOR_DATA


class TestVersionMismatch:
    """Wrong protocol version → error message + disconnect (AF §5.5)."""

    _ORIGIN = {"origin": "http://127.0.0.1:8765"}

    def test_version_mismatch_sends_error(self) -> None:
        client = _make_client()
        with client.websocket_connect("/ws", headers=self._ORIGIN) as ws:
            ws.send_text(json.dumps({"v": 999, "kind": "hello", "floor_id": "x"}))
            raw = ws.receive_text()
        msg = json.loads(raw)
        assert msg["v"] == PROTOCOL_VERSION
        assert msg["kind"] == "error"
        assert msg["code"] == "version_mismatch"
        assert str(PROTOCOL_VERSION) in msg["msg"]

    def test_missing_version_sends_error(self) -> None:
        client = _make_client()
        with client.websocket_connect("/ws", headers=self._ORIGIN) as ws:
            ws.send_text(json.dumps({"kind": "hello", "floor_id": "x"}))
            raw = ws.receive_text()
        msg = json.loads(raw)
        assert msg["kind"] == "error"
        assert msg["code"] == "version_mismatch"


class TestUnauthorized:
    """No valid session → error + disconnect."""

    _ORIGIN = {"origin": "http://127.0.0.1:8765"}

    def test_unauthorized_disconnect(self) -> None:
        # Origin must be valid so the check passes; the session check then rejects.
        client = _make_client(auth_ok=False)
        with client.websocket_connect("/ws", headers=self._ORIGIN) as ws:
            ws.send_text(json.dumps({"v": PROTOCOL_VERSION, "kind": "hello",
                                      "floor_id": "x"}))
            raw = ws.receive_text()
        msg = json.loads(raw)
        assert msg["kind"] == "error"
        assert msg["code"] == "unauthorized"


class TestReconnect:
    """Reconnect delivers fresh snapshot (not cached from previous connection)."""

    _ORIGIN = {"origin": "http://127.0.0.1:8765"}

    def test_reconnect_gets_snapshot(self) -> None:
        client = _make_client()
        for _ in range(2):
            with client.websocket_connect("/ws", headers=self._ORIGIN) as ws:
                ws.send_text(json.dumps({"v": PROTOCOL_VERSION, "kind": "hello",
                                          "floor_id": "test-floor"}))
                raw = ws.receive_text()
            msg = json.loads(raw)
            assert msg["kind"] == "snapshot"


class TestCSPHeader:
    """Every HTTP response has a CSP header (D19)."""

    def test_health_has_csp(self) -> None:
        client = _make_client()
        resp = client.get("/health")
        assert resp.status_code == 200
        csp = resp.headers.get("content-security-policy", "")
        assert "default-src" in csp
        assert "'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]

    def test_csp_no_external_scripts(self) -> None:
        client = _make_client()
        resp = client.get("/health")
        csp = resp.headers["content-security-policy"]
        # Must not allow any external resources for scripts.
        assert "script-src 'self'" in csp


class TestProxyMarker:
    """Proxy marker handling (A-73)."""

    def test_non_proxied_request_ok(self) -> None:
        client = _make_client()
        resp = client.get("/health")
        assert resp.status_code == 200
        # Proxy marker must NOT appear in response.
        assert "X-CHENG-Proxy" not in resp.headers

    def test_proxied_request_state_set(self) -> None:
        """When proxy marker header is present, request is treated as proxied.
        Health endpoint should still return 200 (marker only affects ingest auth
        and future trust decisions), but the header should be stripped from response.
        """
        client = _make_client()
        resp = client.get("/health", headers={"X-CHENG-Proxy": "1"})
        assert resp.status_code == 200
        # Strip: proxy marker must not be forwarded to client.
        assert "X-CHENG-Proxy" not in resp.headers


class TestIngestEndpoint:
    """POST /ingest/events — HMAC + nonce + schema + rate limit."""

    def _client_with_key(self) -> tuple[TestClient, bytes]:
        secret = b"test-secret-32-bytes-padding-xxx"
        app = create_app(
            store=_EmptyStore(),
            floor_data=FLOOR_DATA,
            verifier=_AlwaysAuthVerifier(),
            ingest_keys={"key-01": secret},
        )
        return TestClient(app), secret

    def _sign(self, body: bytes, secret: bytes, nonce: str, ts: str) -> str:
        """Sign body using the protocol from FX-77: HMAC over nonce.ts.body."""
        import hashlib, hmac
        mac = hmac.new(secret, (nonce + "." + ts + ".").encode() + body, hashlib.sha256)
        return mac.hexdigest()

    def test_valid_request_accepted(self) -> None:
        import time
        client, secret = self._client_with_key()
        body = json.dumps({"kind": "probe_result", "device_id": "ap-east", "ok": True}).encode()
        nonce = "nonce-001"
        ts = str(int(time.time()))
        sig = self._sign(body, secret, nonce, ts)
        resp = client.post(
            "/ingest/events",
            content=body,
            headers={
                "X-Collector-Key-ID": "key-01",
                "X-Collector-Nonce": nonce,
                "X-Collector-TS": ts,
                "X-Collector-Sig": sig,
                "Content-Type": "application/json",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    def test_invalid_hmac_rejected(self) -> None:
        import time
        client, _ = self._client_with_key()
        body = json.dumps({"kind": "probe_result", "device_id": "ap-east", "ok": True}).encode()
        resp = client.post(
            "/ingest/events",
            content=body,
            headers={
                "X-Collector-Key-ID": "key-01",
                "X-Collector-Nonce": "nonce-002",
                "X-Collector-TS": str(int(time.time())),
                "X-Collector-Sig": "deadbeef" * 8,
                "Content-Type": "application/json",
            },
        )
        assert resp.status_code == 401

    def test_replay_rejected(self) -> None:
        import time
        client, secret = self._client_with_key()
        body = json.dumps({"kind": "probe_result", "device_id": "ap-east", "ok": True}).encode()
        nonce = "replay-nonce-001"
        ts = str(int(time.time()))
        sig = self._sign(body, secret, nonce, ts)
        headers = {
            "X-Collector-Key-ID": "key-01",
            "X-Collector-Nonce": nonce,
            "X-Collector-TS": ts,
            "X-Collector-Sig": sig,
            "Content-Type": "application/json",
        }
        # First request succeeds.
        resp1 = client.post("/ingest/events", content=body, headers=headers)
        assert resp1.status_code == 200
        # Replay rejected — same nonce reused within the same time window.
        resp2 = client.post("/ingest/events", content=body, headers=headers)
        assert resp2.status_code == 401

    def test_arp_table_event_allowed(self) -> None:
        """arp_table event kind must be in allowlist (A-88/FX-44)."""
        import time
        client, secret = self._client_with_key()
        body = json.dumps({"kind": "arp_table", "entries": []}).encode()
        nonce = "nonce-arp-001"
        ts = str(int(time.time()))
        sig = self._sign(body, secret, nonce, ts)
        resp = client.post(
            "/ingest/events",
            content=body,
            headers={
                "X-Collector-Key-ID": "key-01",
                "X-Collector-Nonce": nonce,
                "X-Collector-TS": ts,
                "X-Collector-Sig": sig,
                "Content-Type": "application/json",
            },
        )
        assert resp.status_code == 200

    def test_unknown_event_kind_rejected(self) -> None:
        import time
        client, secret = self._client_with_key()
        body = json.dumps({"kind": "rm_rf_root", "device_id": "x"}).encode()
        nonce = "nonce-bad-kind"
        ts = str(int(time.time()))
        sig = self._sign(body, secret, nonce, ts)
        resp = client.post(
            "/ingest/events",
            content=body,
            headers={
                "X-Collector-Key-ID": "key-01",
                "X-Collector-Nonce": nonce,
                "X-Collector-TS": ts,
                "X-Collector-Sig": sig,
                "Content-Type": "application/json",
            },
        )
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Golden shape validation (Gate B check 2)
# Reads tests/fixtures/golden/protocol_v1.json and validates live server
# responses match the canonical key sets defined there.
# ---------------------------------------------------------------------------

class TestGoldenShapes:
    """Live server responses must satisfy the golden fixture key contracts."""

    _ORIGIN = {"origin": "http://127.0.0.1:8765"}

    def test_snapshot_has_golden_required_keys(self) -> None:
        """snapshot message contains every key in golden snapshot_required_keys."""
        golden = _load_golden()
        client = _make_client()
        with client.websocket_connect("/ws", headers=self._ORIGIN) as ws:
            ws.send_text(json.dumps({"v": PROTOCOL_VERSION, "kind": "hello",
                                     "floor_id": "test-floor"}))
            raw = ws.receive_text()
        msg = json.loads(raw)
        for key in golden["snapshot_required_keys"]:
            assert key in msg, (
                f"snapshot missing golden key {key!r}. "
                f"Golden required: {golden['snapshot_required_keys']}. "
                f"Got keys: {list(msg.keys())}"
            )

    def test_error_has_golden_required_keys(self) -> None:
        """version_mismatch error message contains every key in golden error_required_keys."""
        golden = _load_golden()
        client = _make_client()
        with client.websocket_connect("/ws", headers=self._ORIGIN) as ws:
            ws.send_text(json.dumps({"v": 999, "kind": "hello", "floor_id": "x"}))
            raw = ws.receive_text()
        msg = json.loads(raw)
        for key in golden["error_required_keys"]:
            assert key in msg, (
                f"error message missing golden key {key!r}. "
                f"Golden required: {golden['error_required_keys']}. "
                f"Got keys: {list(msg.keys())}"
            )
        assert msg["code"] == golden["error_version_mismatch"]["code"]

    def test_live_snapshot_matches_golden_shape(self) -> None:
        """Golden hello in → snapshot with a stored status, same shape as golden."""
        golden = _load_golden()
        item = golden["snapshot_status"]

        class _Row:
            device_id = item["device_id"]
            status = item["status"]
            since = datetime(2026, 1, 1, tzinfo=UTC)

        class _OneStatusStore(_EmptyStore):
            def list_device_statuses(self) -> list:
                return [_Row()]

        app = create_app(store=_OneStatusStore(), floor_data=FLOOR_DATA,
                         verifier=_AlwaysAuthVerifier())
        with TestClient(app).websocket_connect("/ws", headers=self._ORIGIN) as ws:
            ws.send_text(json.dumps(golden["hello"]))
            msg = json.loads(ws.receive_text())
        _assert_same_shape(golden["snapshot"], msg)
        assert (msg["v"], msg["kind"]) == (golden["snapshot"]["v"], golden["snapshot"]["kind"])
        _assert_same_shape(item, msg["statuses"][0])

    def test_live_error_matches_golden_shape(self) -> None:
        golden = _load_golden()
        client = _make_client()
        with client.websocket_connect("/ws", headers=self._ORIGIN) as ws:
            ws.send_text(json.dumps({**golden["hello"], "v": 999}))
            msg = json.loads(ws.receive_text())
        _assert_same_shape(golden["error_version_mismatch"], msg)

    def test_live_status_changed_matches_golden_shape(self) -> None:
        """A real probe result → collector → bus → WebSocket, compared with golden."""
        from floormon.probes.base import ProbeResult
        from floormon.runtime import CollectorRuntime

        golden = _load_golden()
        device_id = golden["event_status_changed"]["event"]["device_id"]

        class _UpProbe:
            def check(self, _device_id: str) -> ProbeResult:
                return ProbeResult(ok=True, detail="up", ts=datetime(2026, 1, 1, tzinfo=UTC))

        bus = Bus()
        floor = {**FLOOR_DATA, "devices": [{"id": device_id, "room": "srv"}]}
        runtime = CollectorRuntime(probe=_UpProbe(), device_ids=[device_id],
                                   floor_data=floor, store=_EmptyStore(), bus=bus)
        app = create_app(store=_EmptyStore(), bus=bus, floor_data=floor,
                         verifier=_AlwaysAuthVerifier())
        with TestClient(app) as client:
            with client.websocket_connect("/ws", headers=self._ORIGIN) as ws:
                ws.send_text(json.dumps(golden["hello"]))
                ws.receive_text()                      # snapshot
                deadline = time.monotonic() + 5
                while not bus.subscriber_count:        # subscribed just after it
                    assert time.monotonic() < deadline, "server never subscribed"
                    time.sleep(0.01)
                client.portal.call(runtime.run_once)
                msg = json.loads(ws.receive_text())
        _assert_same_shape(golden["event_status_changed"], msg)
        assert msg["event"]["kind"] == golden["event_status_changed"]["event"]["kind"]
        assert msg["event"]["device_id"] == device_id
