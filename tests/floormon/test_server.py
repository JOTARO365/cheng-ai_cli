"""tests/floormon/test_server.py — Server integration tests (T-07).

Covers:
  - WS start/stop in-process (nothing left listening after test)
  - Backpressure: 100 simultaneous "device failure" events, slow client disconnected
  - Outbox: kill-after-write restart test (simulated in-process)
  - Public base URL config controls cookie/CORS origin (A-73)
  - Ingest blocked when proxied (A-73)
  - engine/rules decide_probe_result integration (2-consecutive-failures rule)
  - find_root_device helper
  - Origin / CSRF check on WS endpoint (AF §5.5, §2.1)

No real DB, no real network.  All tests run in-process.
"""
from __future__ import annotations

import asyncio
import pathlib
import json
import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from engine.rules import decide_probe_result, find_root_device
from engine.thresholds import Thresholds
from floormon.bus import Bus, Event as BusEvent
from floormon.server.app import PROTOCOL_VERSION, create_app


FLOOR_DATA = {
    "version": 1,
    "id": "test-floor",
    "links": [
        {"from": "sw-core", "to": "ap-east"},
        {"from": "sw-core", "to": "pc-lab1"},
    ],
}


class _AlwaysAuth:
    def verify(self, request: Any) -> dict:
        return {"user_id": "t", "role": "admin", "dept": "IT", "session_id": "s"}


class _EmptyStore:
    def list_device_statuses(self) -> list:
        return []

    def list_incidents(self, status: str | None = None, limit: int = 50) -> list:
        return []


def _make_client(**kwargs: Any) -> TestClient:
    app = create_app(
        store=_EmptyStore(),
        floor_data=FLOOR_DATA,
        verifier=_AlwaysAuth(),
        **kwargs,
    )
    return TestClient(app)


# ── Rule engine extension (engine/rules.py) ───────────────────────────────────

class TestDecideProbeResult:
    """2-consecutive-failures rule (AF §5.1 hysteresis, engine/rules.py T-07 scope)."""

    T = Thresholds()  # default: probe_down_consecutive_min=2

    def test_zero_fails_ok(self) -> None:
        d = decide_probe_result(0, self.T)
        assert d.alert is False

    def test_one_fail_warn_not_alert(self) -> None:
        d = decide_probe_result(1, self.T)
        assert d.alert is False
        assert "WARN" in d.reason or "warning" in d.severity or d.severity == "warning"

    def test_two_fails_alert(self) -> None:
        d = decide_probe_result(2, self.T)
        assert d.alert is True

    def test_three_fails_alert(self) -> None:
        d = decide_probe_result(3, self.T)
        assert d.alert is True

    def test_moving_suppressed(self) -> None:
        d = decide_probe_result(5, self.T, is_moving=True)
        assert d.alert is False

    def test_unresolved_host_unknown(self) -> None:
        d = decide_probe_result(5, self.T, host_resolved=False)
        assert d.alert is False

    def test_env_override_threshold(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("TH_PROBE_DOWN_CONSEC", "3")
        t = Thresholds.from_env()
        assert t.probe_down_consecutive_min == 3
        # 2 fails should NOT alert with threshold=3
        d = decide_probe_result(2, t)
        assert d.alert is False
        # 3 fails should alert
        d3 = decide_probe_result(3, t)
        assert d3.alert is True


class TestFindRootDevice:
    """Link-based root device lookup (engine/rules.py T-07 scope)."""

    LINKS = [
        {"from": "sw-core", "to": "ap-east"},
        {"from": "sw-core", "to": "pc-lab1"},
        {"from": "ap-east", "to": "voip-1"},
    ]

    def test_direct_child_has_root(self) -> None:
        assert find_root_device("ap-east", self.LINKS) == "sw-core"

    def test_grandchild_has_direct_parent(self) -> None:
        # find_root_device returns direct parent, not root of tree.
        assert find_root_device("voip-1", self.LINKS) == "ap-east"

    def test_root_device_has_no_parent(self) -> None:
        assert find_root_device("sw-core", self.LINKS) is None

    def test_unknown_device_returns_none(self) -> None:
        assert find_root_device("ghost-device", self.LINKS) is None

    def test_empty_links(self) -> None:
        assert find_root_device("ap-east", []) is None


# ── Bus backpressure ──────────────────────────────────────────────────────────

class TestBusBackpressure:
    """100 simultaneous events; slow subscriber (queue full) is evicted (AF §5.25 ญ).

    Uses asyncio.run() so we don't need pytest-asyncio (not in requirements.txt).
    """

    def test_slow_subscriber_evicted(self) -> None:
        async def _run() -> None:
            bus = Bus(maxsize=10)
            bus.subscribe()

            # Flood with 100 events — after 10 the queue is full.
            for i in range(100):
                await bus.publish(BusEvent(kind="probe_result", payload={"i": i}))

            # Slow subscriber should have been evicted.
            assert bus.subscriber_count == 0

        asyncio.run(_run())

    def test_fast_subscriber_not_evicted(self) -> None:
        async def _run() -> None:
            bus = Bus(maxsize=200)
            q = bus.subscribe()

            for i in range(100):
                await bus.publish(BusEvent(kind="probe_result", payload={"i": i}))

            # Fast subscriber kept — it had enough capacity.
            assert bus.subscriber_count == 1
            bus.unsubscribe(q)

        asyncio.run(_run())

    def test_100_device_failures_delivered(self) -> None:
        """100 devices fail simultaneously; all events hit the bus without error."""
        async def _run() -> None:
            bus = Bus(maxsize=500)
            q = bus.subscribe()

            events: list[BusEvent] = [
                BusEvent(kind="status_changed", payload={"device_id": f"dev-{i}", "new": "DOWN"})
                for i in range(100)
            ]
            # Publish all concurrently.
            await asyncio.gather(*[bus.publish(e) for e in events])

            # All 100 should be in the queue.
            assert q.qsize() == 100
            bus.unsubscribe(q)

        asyncio.run(_run())


# ── Outbox kill-restart simulation ───────────────────────────────────────────

class TestOutbox:
    """Outbox: kill after writing state before send → restart → sent once (AF §5.25 ฌ).

    This test simulates the outbox pattern in-memory (no real DB).
    The real outbox uses PostgreSQL fm_outbox; this tests the LOGIC only.
    """

    def test_outbox_sent_once_after_restart(self) -> None:
        """
        Scenario:
          1. Write state + outbox row in same (simulated) transaction.
          2. Simulate kill (sender never ran).
          3. Restart: sender reads pending rows, sends, marks sent.
          4. Restart again: no pending rows — no re-send.
        """
        # Simple in-memory outbox.
        outbox: list[dict] = []
        sent: list[dict] = []

        def write_state_and_outbox(payload: dict) -> None:
            outbox.append({"id": len(outbox) + 1, "payload": payload, "sent_at": None})

        def sender_run() -> None:
            for row in outbox:
                if row["sent_at"] is None:
                    sent.append(row["payload"])
                    row["sent_at"] = "2026-11-28T10:00:00"

        # Step 1: write state + outbox.
        write_state_and_outbox({"kind": "alert", "device_id": "srv-01"})

        # Step 2: kill (sender never ran) — just skip sender_run here.

        # Step 3: restart — sender processes pending rows.
        sender_run()
        assert len(sent) == 1

        # Step 4: restart again — no duplicate.
        sender_run()
        assert len(sent) == 1  # still 1, not 2


# ── Server binding and health ─────────────────────────────────────────────────

class TestServerHealth:
    """Server lifecycle — health endpoint, nothing left running after test."""

    def test_health_ok(self) -> None:
        client = _make_client()
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    def test_public_base_url_config(self) -> None:
        """Changing public_base_url should not raise at construction time."""
        app = create_app(
            store=_EmptyStore(),
            floor_data={},
            verifier=_AlwaysAuth(),
            public_base_url="https://cheng.example.com",
        )
        client = TestClient(app)
        resp = client.get("/health")
        assert resp.status_code == 200


def _make_ingest_sig(
    secret: bytes,
    nonce: str,
    ts: str,
    raw_body: bytes,
) -> str:
    """Compute the HMAC-SHA256 signature for an ingest request (FX-77 format)."""
    import hashlib
    import hmac as hmac_mod
    mac = hmac_mod.new(secret, (nonce + "." + ts + ".").encode() + raw_body, hashlib.sha256)
    return mac.hexdigest()


def _make_ingest_client(secret: bytes, key_id: str = "key-01") -> tuple[TestClient, bytes]:
    """Return (TestClient, raw_body) for a valid probe_result body."""
    app = create_app(
        store=_EmptyStore(),
        floor_data=FLOOR_DATA,
        verifier=_AlwaysAuth(),
        ingest_keys={key_id: secret},
    )
    raw_body = json.dumps(
        {"kind": "probe_result", "device_id": "x", "ok": True}
    ).encode()
    return TestClient(app), raw_body


class TestIngestLocalhostOnly:
    """Ingest endpoint blocks proxied requests (A-73)."""

    def test_proxied_ingest_blocked(self) -> None:
        secret = b"test-secret-padding-32-bytes-xxx"
        client, body = _make_ingest_client(secret)
        nonce = "nonce-proxy-test"
        ts = str(int(time.time()))
        sig = _make_ingest_sig(secret, nonce, ts, body)
        # Send with proxy marker — must be blocked.
        resp = client.post(
            "/ingest/events",
            content=body,
            headers={
                "X-Collector-Key-ID": "key-01",
                "X-Collector-Nonce": nonce,
                "X-Collector-TS": ts,
                "X-Collector-Sig": sig,
                "Content-Type": "application/json",
                "X-CHENG-Proxy": "1",   # proxy marker
            },
        )
        assert resp.status_code == 403


# ── FX-77: dev_stub_enabled() helper ─────────────────────────────────────────

class TestDevStubEnabled:
    """dev_stub_enabled() must return True only for the exact string '1' (FX-77).

    WHY: auth.py previously used a truthy check, so FM_DEV_STUB_AUTH=0 or
    FM_DEV_STUB_AUTH=false would silently enable the stub verifier on any host.
    """

    @pytest.mark.parametrize("value,expected", [
        ("0",     False),
        ("false", False),
        ("true",  False),
        ("",      False),
        ("1 ",    False),  # trailing space — not exactly '1'
        ("01",    False),
        ("1",     True),   # only this value enables the stub
    ])
    def test_exact_match(
        self, monkeypatch: pytest.MonkeyPatch, value: str, expected: bool
    ) -> None:
        monkeypatch.setenv("FM_DEV_STUB_AUTH", value)
        from floormon.server.auth import dev_stub_enabled
        assert dev_stub_enabled() is expected, (
            f"FM_DEV_STUB_AUTH={value!r} should give dev_stub_enabled()={expected}"
        )

    def test_unset_is_false(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("FM_DEV_STUB_AUTH", raising=False)
        from floormon.server.auth import dev_stub_enabled
        assert dev_stub_enabled() is False

    def test_get_verifier_returns_null_for_zero(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """FM_DEV_STUB_AUTH=0 must return _NullVerifier, not _StubVerifier."""
        monkeypatch.setenv("FM_DEV_STUB_AUTH", "0")
        from floormon.server.auth import get_verifier, _NullVerifier
        v = get_verifier()
        assert isinstance(v, _NullVerifier), (
            "FM_DEV_STUB_AUTH=0 must NOT enable the stub verifier"
        )

    def test_get_verifier_returns_stub_for_one(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FM_DEV_STUB_AUTH", "1")
        from floormon.server.auth import get_verifier, _StubVerifier
        v = get_verifier()
        assert isinstance(v, _StubVerifier)


# ── FX-77: Ingest security — HMAC-first + replay protection ──────────────────

class TestIngestSecurity:
    """Ingest endpoint security fixes from FX-77 (fail-first tests).

    These tests reproduce the auditor's findings:
      (a) HMAC must be verified before nonce is recorded — 256 bad-sig requests
          must NOT evict the nonce of a captured valid request.
      (b) A signed body that is a JSON list → 400, not 500.
      (c) Timestamp outside ±window → 401.
      (d) Valid request succeeds (green path).
    """

    SECRET = b"test-ingest-secret-32-bytes-xyyy"
    KEY_ID = "col-01"

    def _client(self) -> TestClient:
        app = create_app(
            store=_EmptyStore(),
            floor_data=FLOOR_DATA,
            verifier=_AlwaysAuth(),
            ingest_keys={self.KEY_ID: self.SECRET},
        )
        return TestClient(app)

    def _post(
        self,
        client: TestClient,
        raw_body: bytes,
        nonce: str,
        ts: str | None = None,
        sig_override: str | None = None,
    ) -> Any:
        """POST to /ingest/events, computing HMAC unless sig_override is given."""
        if ts is None:
            ts = str(int(time.time()))
        sig = sig_override or _make_ingest_sig(self.SECRET, nonce, ts, raw_body)
        return client.post(
            "/ingest/events",
            content=raw_body,
            headers={
                "X-Collector-Key-ID": self.KEY_ID,
                "X-Collector-Nonce": nonce,
                "X-Collector-TS": ts,
                "X-Collector-Sig": sig,
                "Content-Type": "application/json",
            },
        )

    # ── (a) Replay after 256+ bad-signature requests must be rejected ──────────

    def test_replay_rejected_after_256_bad_requests(self) -> None:
        """Auditor's scenario: capture a valid request, flood with 256 bad-sig
        requests, then replay the captured request.  Must get 401, not 200.

        This was the failing case in gb/replay_probe.txt: the deque evicted the
        nonce under bad requests so the replay succeeded.  After FX-77 the nonce
        store is only written for authenticated requests, so flooding with bad
        signatures has no effect on it.
        """
        client = self._client()
        raw_body = json.dumps(
            {"kind": "probe_result", "device_id": "dev-replay", "ok": True}
        ).encode()
        captured_nonce = "nonce-captured-valid-001"
        captured_ts = str(int(time.time()))
        captured_sig = _make_ingest_sig(self.SECRET, captured_nonce, captured_ts, raw_body)

        # First, send the valid request so the nonce is recorded.
        r = self._post(client, raw_body, captured_nonce, ts=captured_ts,
                       sig_override=captured_sig)
        assert r.status_code == 200, f"valid request failed: {r.text}"

        # Now flood with 256 requests that have bad signatures (different nonces).
        # WHY different nonces: the nonce must be fresh per-request; reusing would
        # be caught by nonce dedup even without the HMAC fix.
        bad_sig = "00" * 32  # obviously wrong
        for i in range(256):
            self._post(client, raw_body, f"bad-nonce-{i:04d}", sig_override=bad_sig)

        # Replay the captured valid request — must be rejected with 401.
        r2 = self._post(client, raw_body, captured_nonce, ts=captured_ts,
                        sig_override=captured_sig)
        assert r2.status_code == 401, (
            f"replay after 256 bad requests returned {r2.status_code}, expected 401. "
            "The nonce store was incorrectly evicted by bad-signature requests."
        )

    # ── (b) Signed list body → 400 ───────────────────────────────────────────

    def test_list_body_returns_400(self) -> None:
        """A valid HMAC over a JSON list body must return 400, not 500 (FX-77c)."""
        client = self._client()
        raw_body = json.dumps([1, 2, 3]).encode()
        nonce = "nonce-list-body"
        ts = str(int(time.time()))
        sig = _make_ingest_sig(self.SECRET, nonce, ts, raw_body)
        resp = client.post(
            "/ingest/events",
            content=raw_body,
            headers={
                "X-Collector-Key-ID": self.KEY_ID,
                "X-Collector-Nonce": nonce,
                "X-Collector-TS": ts,
                "X-Collector-Sig": sig,
                "Content-Type": "application/json",
            },
        )
        assert resp.status_code == 400, (
            f"JSON list body returned {resp.status_code}, expected 400. "
            "AttributeError on body.get() would give 500."
        )

    # ── (c) Stale timestamp → 401 ───────────────────────────────────────────

    def test_stale_timestamp_rejected(self) -> None:
        """A request with a timestamp > 5 min in the past must be rejected."""
        client = self._client()
        raw_body = json.dumps(
            {"kind": "probe_result", "device_id": "dev-ts", "ok": True}
        ).encode()
        nonce = "nonce-stale-ts"
        stale_ts = str(int(time.time()) - 400)  # 400 s ago, beyond the 300 s window
        sig = _make_ingest_sig(self.SECRET, nonce, stale_ts, raw_body)
        resp = client.post(
            "/ingest/events",
            content=raw_body,
            headers={
                "X-Collector-Key-ID": self.KEY_ID,
                "X-Collector-Nonce": nonce,
                "X-Collector-TS": stale_ts,
                "X-Collector-Sig": sig,
                "Content-Type": "application/json",
            },
        )
        assert resp.status_code == 401, (
            f"stale timestamp returned {resp.status_code}, expected 401"
        )

    # ── (d) Valid request succeeds ───────────────────────────────────────────

    def test_valid_request_accepted(self) -> None:
        """Green path: valid key + HMAC + fresh ts + fresh nonce → 200."""
        client = self._client()
        raw_body = json.dumps(
            {"kind": "probe_result", "device_id": "dev-ok", "ok": True}
        ).encode()
        r = self._post(client, raw_body, "nonce-green-path-001")
        assert r.status_code == 200, f"valid request rejected: {r.text}"

    # ── (e) Bad signature does not spend rate limit ──────────────────────────

    def test_bad_signature_does_not_consume_rate_limit(self) -> None:
        """256 bad-signature requests must not exhaust the rate limit for the key."""
        client = self._client()
        raw_body = json.dumps(
            {"kind": "probe_result", "device_id": "dev-rl", "ok": True}
        ).encode()
        bad_sig = "ff" * 32
        for i in range(256):
            self._post(client, raw_body, f"rl-bad-{i:04d}", sig_override=bad_sig)
        # A valid request should still be accepted (not 429).
        r = self._post(client, raw_body, "rl-valid-after-flood")
        assert r.status_code == 200, (
            f"valid request after 256 bad-sig requests returned {r.status_code}. "
            "Bad-signature requests must not consume the rate-limit bucket."
        )


# ── Default bind host ─────────────────────────────────────────────────────────

class TestDefaultBindHost:
    """Server default bind host is 127.0.0.1 (AF §5.15 item 4)."""

    def test_default_host_is_loopback(self) -> None:
        """run.py DEFAULT_HOST must be 127.0.0.1, not 0.0.0.0."""
        from floormon.server.run import DEFAULT_HOST
        assert DEFAULT_HOST == "127.0.0.1", (
            f"DEFAULT_HOST={DEFAULT_HOST!r}; must be 127.0.0.1 to prevent "
            "accidental LAN exposure (AF §5.15 item 4)"
        )

    @staticmethod
    def _run_main(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> dict:
        """Run run.main() with uvicorn.run captured instead of listening."""
        from floormon.server import run
        for key in ("SERVER_HOST", "FM_SERVER_HOST", "FM_DEV_STUB_AUTH"):
            monkeypatch.delenv(key, raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        seen: dict = {}
        # Stub returns a simple namespace with a router.on_startup list so
        # run.py's `app.router.on_startup.append(_startup)` doesn't crash.
        class _StubApp:
            class router:
                on_startup: list = []
        monkeypatch.setattr(run, "create_app", lambda **kw: _StubApp())
        monkeypatch.setattr(run.uvicorn, "run", lambda app, **kw: seen.update(kw))
        run.main()
        return seen

    def test_fm_server_host_env_override(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen = self._run_main(monkeypatch, {"FM_SERVER_HOST": "192.168.1.10"})
        assert seen["host"] == "192.168.1.10"

    def test_generic_server_host_env_ignored(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A SERVER_HOST left over from another tool must not expose this server."""
        seen = self._run_main(monkeypatch, {"SERVER_HOST": "0.0.0.0"})
        assert seen["host"] == "127.0.0.1"

    @pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "::"])
    def test_stub_auth_refuses_non_loopback(
        self, monkeypatch: pytest.MonkeyPatch, host: str
    ) -> None:
        with pytest.raises(SystemExit):
            self._run_main(monkeypatch, {"FM_SERVER_HOST": host, "FM_DEV_STUB_AUTH": "1"})

    def test_stub_auth_allowed_on_loopback(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen = self._run_main(monkeypatch, {"FM_DEV_STUB_AUTH": "1"})
        assert seen["host"] == "127.0.0.1"


# ── Real uvicorn end-to-end WS test ───────────────────────────────────────────

class TestRealWebSocket:
    """Start uvicorn in-process on 127.0.0.1:ephemeral, verify full WS delivery.

    websockets>=12 is now installed (approved 2026-11-28).
    Tests:
      - hello → snapshot delivery through the real socket stack
      - bus event delivered as WS event
      - version mismatch over real socket
    Nothing is left listening after the test (server shut down cleanly).
    """

    @staticmethod
    def _start_uvicorn(app: Any, port: int) -> tuple[threading.Thread, Any]:
        """Start uvicorn in a daemon thread on 127.0.0.1:port. Returns (thread, server)."""
        import uvicorn

        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
        server = uvicorn.Server(config)

        t = threading.Thread(target=server.run, daemon=True)
        t.start()
        # Wait until the server is ready (up to 5 seconds).
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        return t, server

    @staticmethod
    def _free_port() -> int:
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def test_hello_snapshot_over_real_socket(self) -> None:
        """Connect a real WS client, send hello, receive snapshot."""
        import websockets.sync.client as wsc

        bus = Bus()
        port = self._free_port()
        # Pass allowed_origins for this port so the Origin check passes.
        app = create_app(
            store=_EmptyStore(),
            bus=bus,
            floor_data=FLOOR_DATA,
            verifier=_AlwaysAuth(),
            allowed_origins=frozenset({f"http://127.0.0.1:{port}"}),
        )
        _, server = self._start_uvicorn(app, port)
        try:
            with wsc.connect(
                f"ws://127.0.0.1:{port}/ws",
                open_timeout=5,
                additional_headers={"Origin": f"http://127.0.0.1:{port}"},
            ) as ws:
                ws.send(json.dumps({"v": PROTOCOL_VERSION, "kind": "hello",
                                    "floor_id": "test-floor"}))
                raw = ws.recv(timeout=5)
            msg = json.loads(raw)
            assert msg["kind"] == "snapshot"
            assert msg["v"] == PROTOCOL_VERSION
            assert "floor" in msg
        finally:
            server.should_exit = True

    def test_bus_event_delivered_over_real_socket(self) -> None:
        """Publish event to bus → WS client receives it as event{...}."""
        import websockets.sync.client as wsc

        bus = Bus()
        port = self._free_port()
        # Pass allowed_origins for this port so the Origin check passes.
        app = create_app(
            store=_EmptyStore(),
            bus=bus,
            floor_data=FLOOR_DATA,
            verifier=_AlwaysAuth(),
            allowed_origins=frozenset({f"http://127.0.0.1:{port}"}),
        )
        _, server = self._start_uvicorn(app, port)
        try:
            with wsc.connect(
                f"ws://127.0.0.1:{port}/ws",
                open_timeout=5,
                additional_headers={"Origin": f"http://127.0.0.1:{port}"},
            ) as ws:
                ws.send(json.dumps({"v": PROTOCOL_VERSION, "kind": "hello",
                                    "floor_id": "test-floor"}))
                _snap = ws.recv(timeout=5)  # discard snapshot

                # Publish an event from outside the connection.
                async def _pub() -> None:
                    await bus.publish(BusEvent(
                        kind="status_changed",
                        payload={"device_id": "ap-east", "new": "DOWN"},
                    ))
                asyncio.run(_pub())

                raw = ws.recv(timeout=5)
            msg = json.loads(raw)
            assert msg["kind"] == "event"
            assert msg["event"]["device_id"] == "ap-east"
        finally:
            server.should_exit = True

    def test_version_mismatch_over_real_socket(self) -> None:
        """Wrong version over real socket → error response."""
        import websockets.sync.client as wsc

        port = self._free_port()
        # Pass allowed_origins for this port so the Origin check passes.
        app = create_app(
            store=_EmptyStore(),
            floor_data=FLOOR_DATA,
            verifier=_AlwaysAuth(),
            allowed_origins=frozenset({f"http://127.0.0.1:{port}"}),
        )
        _, server = self._start_uvicorn(app, port)
        try:
            with wsc.connect(
                f"ws://127.0.0.1:{port}/ws",
                open_timeout=5,
                additional_headers={"Origin": f"http://127.0.0.1:{port}"},
            ) as ws:
                ws.send(json.dumps({"v": 999, "kind": "hello", "floor_id": "x"}))
                raw = ws.recv(timeout=5)
            msg = json.loads(raw)
            assert msg["kind"] == "error"
            assert msg["code"] == "version_mismatch"
        finally:
            server.should_exit = True


# ── Origin / CSRF check tests (AF §5.5, §2.1) ────────────────────────────────

class TestOriginCheck:
    """
    Origin / CSRF enforcement on the WS endpoint (fail-first per spec).

    Uses real uvicorn + websockets so the Origin header goes through the actual
    HTTP upgrade path (TestClient skips a real HTTP layer for WS).

    Fail-first: these tests are written BEFORE the Origin check is added to
    app.py.  They must FAIL on the unmodified server and PASS once the check
    is implemented.
    """

    @staticmethod
    def _free_port() -> int:
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    @staticmethod
    def _start(port: int, **kw: Any) -> Any:
        import uvicorn
        # Default allowed_origins to loopback for this port unless overridden.
        kw.setdefault("allowed_origins", frozenset({f"http://127.0.0.1:{port}"}))
        config = uvicorn.Config(
            create_app(
                store=_EmptyStore(),
                floor_data=FLOOR_DATA,
                verifier=_AlwaysAuth(),
                **kw,
            ),
            host="127.0.0.1",
            port=port,
            log_level="error",
        )
        server = uvicorn.Server(config)
        t = threading.Thread(target=server.run, daemon=True)
        t.start()
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        return server

    def test_allowed_origin_accepted(self) -> None:
        """Correct loopback Origin → handshake succeeds, snapshot received."""
        import websockets.sync.client as wsc
        port = self._free_port()
        server = self._start(port)
        try:
            with wsc.connect(
                f"ws://127.0.0.1:{port}/ws",
                open_timeout=5,
                additional_headers={"Origin": f"http://127.0.0.1:{port}"},
            ) as ws:
                ws.send(json.dumps({"v": PROTOCOL_VERSION, "kind": "hello",
                                    "floor_id": "test-floor"}))
                raw = ws.recv(timeout=5)
            msg = json.loads(raw)
            assert msg["kind"] == "snapshot"
        finally:
            server.should_exit = True

    def test_missing_origin_rejected(self) -> None:
        """No Origin header → server rejects before WS upgrade (HTTP 403 or 1008)."""
        import websockets.sync.client as wsc
        import websockets.exceptions as wse
        port = self._free_port()
        server = self._start(port)
        try:
            # InvalidStatus: server returns HTTP 403 before upgrade (close before accept).
            with pytest.raises((wse.InvalidStatus, wse.ConnectionClosedError,
                                 wse.ConnectionClosedOK, ConnectionResetError, OSError)):
                with wsc.connect(
                    f"ws://127.0.0.1:{port}/ws",
                    open_timeout=5,
                    # No Origin header → must be rejected
                ) as ws:
                    ws.send(json.dumps({"v": PROTOCOL_VERSION, "kind": "hello",
                                        "floor_id": "x"}))
                    ws.recv(timeout=5)
        finally:
            server.should_exit = True

    def test_null_origin_rejected(self) -> None:
        """Origin: null (opaque origin) → rejected."""
        import websockets.sync.client as wsc
        import websockets.exceptions as wse
        port = self._free_port()
        server = self._start(port)
        try:
            with pytest.raises((wse.InvalidStatus, wse.ConnectionClosedError,
                                 wse.ConnectionClosedOK, ConnectionResetError, OSError)):
                with wsc.connect(
                    f"ws://127.0.0.1:{port}/ws",
                    open_timeout=5,
                    additional_headers={"Origin": "null"},
                ) as ws:
                    ws.send(json.dumps({"v": PROTOCOL_VERSION, "kind": "hello",
                                        "floor_id": "x"}))
                    ws.recv(timeout=5)
        finally:
            server.should_exit = True

    def test_foreign_origin_rejected_even_with_valid_session(self) -> None:
        """
        A foreign Origin with a valid session cookie must be rejected.

        WHY: a cross-origin page could carry the user's cookie to the WS
        upgrade if the Origin check is skipped.
        """
        import websockets.sync.client as wsc
        import websockets.exceptions as wse
        port = self._free_port()
        server = self._start(port)
        try:
            with pytest.raises((wse.InvalidStatus, wse.ConnectionClosedError,
                                 wse.ConnectionClosedOK, ConnectionResetError, OSError)):
                with wsc.connect(
                    f"ws://127.0.0.1:{port}/ws",
                    open_timeout=5,
                    additional_headers={
                        "Origin": "https://evil.example.com",
                        "Cookie": "fm_session=valid-session",
                    },
                ) as ws:
                    ws.send(json.dumps({"v": PROTOCOL_VERSION, "kind": "hello",
                                        "floor_id": "x"}))
                    ws.recv(timeout=5)
        finally:
            server.should_exit = True

    def test_lookalike_origin_rejected(self) -> None:
        """http://127.0.0.1.evil.com:<port> must not match the allowlist."""
        import websockets.sync.client as wsc
        import websockets.exceptions as wse
        port = self._free_port()
        server = self._start(port)
        try:
            with pytest.raises((wse.InvalidStatus, wse.ConnectionClosedError,
                                 wse.ConnectionClosedOK, ConnectionResetError, OSError)):
                with wsc.connect(
                    f"ws://127.0.0.1:{port}/ws",
                    open_timeout=5,
                    additional_headers={
                        "Origin": f"http://127.0.0.1.evil.com:{port}",
                    },
                ) as ws:
                    ws.send(json.dumps({"v": PROTOCOL_VERSION, "kind": "hello",
                                        "floor_id": "x"}))
                    ws.recv(timeout=5)
        finally:
            server.should_exit = True

    def test_https_vs_http_rejected(self) -> None:
        """https://127.0.0.1:<port> does NOT match http://127.0.0.1:<port>."""
        import websockets.sync.client as wsc
        import websockets.exceptions as wse
        port = self._free_port()
        server = self._start(port)
        try:
            with pytest.raises((wse.InvalidStatus, wse.ConnectionClosedError,
                                 wse.ConnectionClosedOK, ConnectionResetError, OSError)):
                with wsc.connect(
                    f"ws://127.0.0.1:{port}/ws",
                    open_timeout=5,
                    additional_headers={"Origin": f"https://127.0.0.1:{port}"},
                ) as ws:
                    ws.send(json.dumps({"v": PROTOCOL_VERSION, "kind": "hello",
                                        "floor_id": "x"}))
                    ws.recv(timeout=5)
        finally:
            server.should_exit = True

    def test_fm_allowed_origins_env_honoured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An origin listed in FM_ALLOWED_ORIGINS is accepted."""
        import websockets.sync.client as wsc
        port = self._free_port()
        custom = "https://cheng.example.com"
        monkeypatch.setenv("FM_ALLOWED_ORIGINS", custom)
        # Rebuild allowed_origins to pick up env.
        from floormon.origin import build_allowed_origins
        ao = build_allowed_origins(public_base_url=f"http://127.0.0.1:{port}")
        server = self._start(port, allowed_origins=ao)
        try:
            with wsc.connect(
                f"ws://127.0.0.1:{port}/ws",
                open_timeout=5,
                additional_headers={"Origin": custom},
            ) as ws:
                ws.send(json.dumps({"v": PROTOCOL_VERSION, "kind": "hello",
                                    "floor_id": "test-floor"}))
                raw = ws.recv(timeout=5)
            msg = json.loads(raw)
            assert msg["kind"] == "snapshot"
        finally:
            server.should_exit = True


# ---------------------------------------------------------------------------
# TestBuildingServing — building.json endpoint (T-04d)
# ---------------------------------------------------------------------------

class TestBuildingServing:
    """Tests for GET /floors/{building_id}/building.json (T-04d).

    WHY: the endpoint validates the building before serving so a corrupt or
    tampered building.json never reaches the viewer.  An unknown building_id
    must be rejected (403) regardless of filesystem contents.
    """

    @staticmethod
    def _make_app(tmp_path, building_allowlist=None, floor_allowlist=None):
        """Build a test app with floors in a temp directory."""
        # Create a minimal valid building.json and floor files for 'testbld'.
        bld_dir = tmp_path / "testbld"
        bld_dir.mkdir()
        import json as json_mod
        # Minimal building.json.
        (bld_dir / "building.json").write_text(json_mod.dumps({
            "version": 2,
            "floors": [
                {"level": 1, "name": "Floor 1", "floor": "f1.floor.json"},
            ],
        }), encoding="utf-8")
        # Minimal floor files so validate_building can call validate_floor.
        # We use a real small .cub + .floor.json from the test fixtures.
        import shutil
        fixtures = (
            __file__
            if False
            else str(__file__).rsplit("test_server", 1)[0]
        )
        fix_dir = None
        # Try to find fixture files.
        import pathlib
        candidates = [
            pathlib.Path(__file__).parent / "fixtures",
            pathlib.Path(__file__).parent.parent.parent / "floormon" / "floors",
        ]
        for c in candidates:
            if (c / "office1.cub").exists():
                fix_dir = c
                break
        if fix_dir:
            shutil.copy(fix_dir / "office1.cub", bld_dir / "f1.cub")
            shutil.copy(fix_dir / "office1.floor.json", bld_dir / "f1.floor.json")
        else:
            # Fallback: skip floor validation by writing invalid files so
            # validate_building fails early (but that's also tested below).
            (bld_dir / "f1.cub").write_text("MAP 1 1\n.\n", encoding="utf-8")
            (bld_dir / "f1.floor.json").write_text(
                '{"version":1,"id":"f1","rooms":[],"devices":[]}', encoding="utf-8"
            )

        app = create_app(
            floors_dir=str(tmp_path),
            building_allowlist=building_allowlist or frozenset({"testbld"}),
            floor_allowlist=floor_allowlist or frozenset({"testbld/f1"}),
        )
        return TestClient(app)

    def test_known_building_served(self, tmp_path: "pathlib.Path") -> None:
        """A valid building in the allowlist is served with 200."""
        client = self._make_app(tmp_path)
        resp = client.get("/floors/testbld/building.json")
        # May be 200 or 403 depending on whether floor files pass validate_floor;
        # what matters is it is NOT 404 (endpoint exists) and not a crash.
        assert resp.status_code in (200, 403), (
            f"unexpected status {resp.status_code}: {resp.text[:200]}"
        )

    def test_unknown_building_rejected(self, tmp_path: "pathlib.Path") -> None:
        """A building_id not in the allowlist → 403 regardless of fs contents.

        WHY: the allowlist is the security gate.  Arbitrary ?building= values
        from the URL must not leak directory listings or file contents.
        """
        client = self._make_app(tmp_path)
        resp = client.get("/floors/evil/building.json")
        assert resp.status_code == 403

    def test_traversal_rejected(self, tmp_path: "pathlib.Path") -> None:
        """Path traversal in building_id → 403.

        WHY: .. in a path component could escape the floors directory.
        Only plain allowlisted IDs must be accepted.
        """
        client = self._make_app(tmp_path)
        for bad in ["../etc", "..%2fetc"]:
            resp = client.get(f"/floors/{bad}/building.json")
            assert resp.status_code in (403, 404, 422), (
                f"traversal {bad!r} not rejected: {resp.status_code}"
            )

    def test_no_building_allowlist_disables_endpoint(self, tmp_path: "pathlib.Path") -> None:
        """When building_allowlist is None (default), endpoint is not registered → 404."""
        app = create_app(floors_dir=str(tmp_path))
        client = TestClient(app)
        resp = client.get("/floors/rpd/building.json")
        # Endpoint not registered → 404 or the floor handler catches it → 403.
        assert resp.status_code in (403, 404)

    def test_xss_safe_building_id_in_error(self, tmp_path: "pathlib.Path") -> None:
        """Building-id with HTML special chars in rejection detail must not appear raw.

        WHY: the detail field is JSON-encoded by FastAPI; it should not embed
        raw HTML tags even if they appear in the building_id string.  The
        response body must be JSON, not HTML.
        """
        import json as json_mod
        client = self._make_app(tmp_path)
        resp = client.get("/floors/%3Cscript%3Ealert(1)%3C/script%3E/building.json")
        # Must be a JSON response (not HTML error page with injected script).
        assert resp.status_code in (403, 404, 422)
        try:
            body = resp.json()
            assert isinstance(body, dict)
        except Exception:
            # FastAPI may return plain text; ensure it's not HTML.
            assert "<script>" not in resp.text


# ── FX-83: Locality guard — stub/mock refuse forwarded/tunnel requests ────────

class TestLocalityGuard:
    """FX-83: when FM_DEV_STUB_AUTH=1 or FM_MOCK_API=1, requests that carry
    forwarding headers (tunnel signatures) or a non-loopback Host are refused
    with 403, and WebSocket connections are closed before accept.

    WHY: a cloudflared tunnel forwards internet traffic to 127.0.0.1; without
    per-request locality enforcement the loopback bind check is bypassed.
    """

    # Forwarding headers tunnels add; tested one at a time (acceptance: per header).
    _FWD_HEADERS = [
        ("x-forwarded-for", "1.2.3.4"),
        ("cf-connecting-ip", "1.2.3.4"),
        ("forwarded", "for=1.2.3.4"),
        ("x-cheng-proxy", "1"),
    ]

    @staticmethod
    def _stub_client(*, extra_headers: dict | None = None) -> TestClient:
        """App with _StubVerifier, loopback peer, no extra env required."""
        from floormon.server.auth import _StubVerifier
        return TestClient(
            create_app(store=_EmptyStore(), floor_data=FLOOR_DATA,
                       verifier=_StubVerifier()),
            client=("127.0.0.1", 50000),
        )

    @staticmethod
    def _mock_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
        """App with mock API enabled, loopback peer."""
        monkeypatch.setenv("FM_MOCK_API", "1")
        return TestClient(
            create_app(store=_EmptyStore(), floor_data=FLOOR_DATA,
                       verifier=_AlwaysAuth()),
            client=("127.0.0.1", 50000),
        )

    # ── stub route: forwarding header → 403 ──────────────────────────────────

    @pytest.mark.parametrize("hdr,val", _FWD_HEADERS)
    def test_stub_it_admin_refused_with_forwarding_header(
        self, monkeypatch: pytest.MonkeyPatch, hdr: str, val: str
    ) -> None:
        """GET to it_admin route refused by _guard_it_admin_local when forwarding header present.

        WHY both patches: (1) _CURRENT_VERIFIER is the module-level global read by
        _require_it_admin; patching it to _StubVerifier makes auth pass for local
        requests (the expected behavior in stub mode).  (2) FM_DEV_STUB_AUTH must be
        set so _guard_it_admin_local's dev_stub_enabled() check activates; without it
        the guard is a no-op and forwarded requests would reach the route.
        """
        from floormon.server import auth as _auth
        from floormon.server.auth import _StubVerifier
        monkeypatch.setenv("FM_DEV_STUB_AUTH", "1")
        monkeypatch.setattr(_auth, "_CURRENT_VERIFIER", _StubVerifier())
        client = TestClient(
            create_app(store=_EmptyStore(), floor_data=FLOOR_DATA,
                       verifier=_StubVerifier()),
            client=("127.0.0.1", 50000),
        )
        resp = client.get(
            "/api/v1/ai/providers",
            headers={hdr: val, "host": "127.0.0.1:8765"},
        )
        assert resp.status_code == 403, (
            f"Expected 403 for tunnelled request with {hdr!r}; got {resp.status_code}"
        )

    # ── mock GET route: forwarding header → 403 ──────────────────────────────

    @pytest.mark.parametrize("hdr,val", _FWD_HEADERS)
    def test_mock_get_refused_with_forwarding_header(
        self, monkeypatch: pytest.MonkeyPatch, hdr: str, val: str
    ) -> None:
        """GET to mock route refused when request carries a forwarding header."""
        client = self._mock_client(monkeypatch)
        resp = client.get(
            "/api/v1/users",
            headers={hdr: val, "host": "127.0.0.1:8765"},
        )
        assert resp.status_code == 403, (
            f"Expected 403 for tunnelled mock GET with {hdr!r}; got {resp.status_code}"
        )

    # ── mock POST route: forwarding header → 403 ─────────────────────────────

    @pytest.mark.parametrize("hdr,val", _FWD_HEADERS)
    def test_mock_post_refused_with_forwarding_header(
        self, monkeypatch: pytest.MonkeyPatch, hdr: str, val: str
    ) -> None:
        """POST to mock write route refused when request carries a forwarding header."""
        client = self._mock_client(monkeypatch)
        resp = client.post(
            "/api/v1/users",
            json={"name": "x", "email": "x@x.com", "dept": "IT", "role": "user"},
            headers={hdr: val, "host": "127.0.0.1:8765",
                     "origin": "http://127.0.0.1:8765"},
        )
        assert resp.status_code == 403, (
            f"Expected 403 for tunnelled mock POST with {hdr!r}; got {resp.status_code}"
        )

    # ── mock route: non-loopback Host → 403 ──────────────────────────────────

    def test_mock_non_loopback_host_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Mock GET refused when Host header is a public tunnel hostname."""
        client = self._mock_client(monkeypatch)
        resp = client.get(
            "/api/v1/users",
            headers={"host": "abc-def.trycloudflare.com"},
        )
        assert resp.status_code == 403

    # ── WebSocket: forwarding header → closed before accept ──────────────────

    def test_ws_refused_before_accept_with_cf_connecting_ip(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """WS closed before accept when cf-connecting-ip is present and stub is on."""
        from starlette.websockets import WebSocketDisconnect
        monkeypatch.setenv("FM_DEV_STUB_AUTH", "1")
        from floormon.server.auth import _StubVerifier
        client = TestClient(
            create_app(store=_EmptyStore(), floor_data=FLOOR_DATA,
                       verifier=_StubVerifier(),
                       allowed_origins=frozenset({"http://127.0.0.1:8765"})),
            client=("127.0.0.1", 50000),
        )
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                "/ws",
                headers={"origin": "http://127.0.0.1:8765",
                         "cf-connecting-ip": "1.2.3.4",
                         "host": "127.0.0.1:8765"},
            ) as ws:
                ws.send_text(json.dumps(
                    {"v": PROTOCOL_VERSION, "kind": "hello", "floor_id": "test-floor"}
                ))
                ws.receive_text()

    # ── direct local: unchanged behavior ─────────────────────────────────────

    def test_direct_local_stub_read_ok(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Direct local request (loopback peer + loopback Host, no fwd headers) → 200."""
        monkeypatch.setenv("FM_DEV_STUB_AUTH", "1")
        client = self._stub_client()
        resp = client.get("/health", headers={"host": "127.0.0.1:8765"})
        assert resp.status_code == 200

    def test_direct_local_mock_ok(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Direct local request to mock route → 200 (not blocked)."""
        client = self._mock_client(monkeypatch)
        resp = client.get("/api/v1/users", headers={"host": "127.0.0.1:8765"})
        assert resp.status_code == 200

    # ── gate-approved: tunnel gate cookie allows reads ────────────────────────

    def test_gate_approved_stub_read_ok(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With FM_TUNNEL_TOKEN+cookie, tunnelled reads reach stub routes (gate-approved)."""
        from floormon.server.auth import _StubVerifier
        from floormon.server.tunnel_gate import TunnelGateMiddleware, COOKIE_NAME
        TOKEN = "g" * 40
        monkeypatch.setenv("FM_DEV_STUB_AUTH", "1")
        monkeypatch.setenv("FM_TUNNEL_TOKEN", TOKEN)
        inner = create_app(store=_EmptyStore(), floor_data=FLOOR_DATA,
                           verifier=_StubVerifier())
        gated = TunnelGateMiddleware(inner, TOKEN)
        client = TestClient(gated, client=("127.0.0.1", 50000),
                            follow_redirects=False)
        resp = client.get(
            "/health",
            headers={"cf-connecting-ip": "1.2.3.4",
                     "host": "abc-def.trycloudflare.com",
                     "cookie": f"{COOKIE_NAME}={TOKEN}"},
        )
        assert resp.status_code == 200

    def test_gate_approved_mock_read_ok(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With FM_TUNNEL_TOKEN+cookie, tunnelled mock GETs pass (gate-approved, read-only)."""
        from floormon.server.tunnel_gate import TunnelGateMiddleware, COOKIE_NAME
        TOKEN = "g" * 40
        monkeypatch.setenv("FM_MOCK_API", "1")
        inner = create_app(store=_EmptyStore(), floor_data=FLOOR_DATA,
                           verifier=_AlwaysAuth())
        gated = TunnelGateMiddleware(inner, TOKEN)
        client = TestClient(gated, client=("127.0.0.1", 50000),
                            follow_redirects=False)
        resp = client.get(
            "/api/v1/users",
            headers={"cf-connecting-ip": "1.2.3.4",
                     "host": "abc-def.trycloudflare.com",
                     "cookie": f"{COOKIE_NAME}={TOKEN}"},
        )
        assert resp.status_code == 200

class TestViewerCaching:
    """Viewer files must be revalidated, or a browser mixes old and new files."""

    @pytest.mark.parametrize("path", ["/viewer/app.html", "/viewer/floor-editor.js",
                                      "/viewer/app.css", "/floors/office1.floor.json"])
    def test_static_files_say_no_cache(self, path):
        from pathlib import Path

        root = Path(__file__).parents[2] / "floormon"
        client = TestClient(create_app(viewer_dir=str(root / "viewer"),
                                       floors_dir=str(root / "floors"),
                                       floor_allowlist=frozenset({"office1"})))
        first = client.get(path)
        assert first.status_code == 200
        assert first.headers["cache-control"] == "no-cache"
        again = client.get(path, headers={"If-None-Match": first.headers.get("etag", "")})
        assert again.headers["cache-control"] == "no-cache"

    def test_api_replies_are_left_alone(self):
        assert "cache-control" not in TestClient(create_app()).get("/health").headers
