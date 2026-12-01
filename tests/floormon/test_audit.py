"""
tests/floormon/test_audit.py
----------------------------
The audit log: what is recorded, who may read it, and what happens when it
cannot be written.  No database or network (see test_store.py for PostgreSQL).

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_audit.py -q
"""
from __future__ import annotations

import copy
import json

from fastapi.testclient import TestClient

from floormon.bus import Bus
from floormon.probes import lan_scan
from floormon.server import ai_config, auth
from floormon.server.app import create_app
from floormon.server.audit import AuditTrail
from floormon.server.auth import _NullVerifier, _StubVerifier
from floormon.server.run import _LabStore
from floormon.userfloors.monitor import FloorService
from floormon.userfloors.store import FloorStore

ORIGIN = "http://127.0.0.1:8765"
PLAN = {
    "name": "Home", "width": 8, "height": 6,
    "rooms": [{"name": "Desk", "cells": [[x, y] for y in range(1, 4) for x in range(1, 5)]}],
    "devices": [{"id": "router", "type": "router", "pos": [1, 1], "ip": "192.168.1.1"}],
    "links": [],
}


class _SilentProbes:
    def __call__(self, *args, **kwargs):
        from floormon.probes.base import ProbeResult

        class _Probe:
            def check(self, device_id):
                return ProbeResult(device_id=device_id, ok=True)

        return _Probe()


def _client(tmp_path, store=None, verifier=None) -> tuple[TestClient, _LabStore]:
    store = store or _LabStore()
    floor_data: dict = {}
    bus = Bus()
    service = FloorService(FloorStore(tmp_path / "floors"), store=store, bus=bus,
                           floor_data=floor_data, interval_sec=60, probe_factory=_SilentProbes())
    app = create_app(store=store, bus=bus, floor_data=floor_data, user_floors=service,
                     verifier=verifier or _StubVerifier(), public_base_url=ORIGIN,
                     allowed_origins=frozenset({ORIGIN}), monitoring=True)
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000),
                      headers={"origin": ORIGIN}), store


def _log(client: TestClient) -> list[dict]:
    return client.get("/api/v1/auditlog").json()["data"]["entries"]


# ── the recorder ────────────────────────────────────────────────────────────

def test_rows_are_cleaned_and_newest_first():
    trail = AuditTrail(_LabStore())
    assert trail.record("somchai", "a", "t1")
    assert trail.record("evil\r\nname", "b", "x" * 500, note="line\nbreak\x00", count=3, ok=True)
    view = trail.view()
    first, second = view["entries"]
    assert (first["action"], second["action"]) == ("b", "a")
    assert first["user"] == "evil name"
    assert len(first["target"]) == 200
    assert first["detail"] == {"note": "line break ", "count": 3, "ok": True}
    assert view["storage"] == "memory" and view["chain"] == "not_checked"


def test_a_failed_write_is_counted_not_raised(caplog):
    class _Broken(_LabStore):
        def write_audit(self, actor, action, detail=None):
            raise RuntimeError("no right to insert")

    trail = AuditTrail(_Broken())
    assert trail.record("u", "incident_close", "id-1") is False
    assert trail.view()["failures"] == 1
    assert "NOT recorded" in caplog.text


# ── what the routes record ──────────────────────────────────────────────────

def test_incident_actions_are_recorded(tmp_path):
    client, store = _client(tmp_path)
    incident = store.open_incident("down", ["sw"], root_device_id="sw")
    client.post(f"/api/v1/incidents/{incident}/ack", json={})
    client.post(f"/api/v1/incidents/{incident}/close", json={})
    client.post(f"/api/v1/incidents/{incident}/close", json={})       # refused: not recorded
    rows = _log(client)
    assert [r["action"] for r in rows] == ["incident_close", "incident_ack"]
    assert rows[0]["target"] == str(incident) and rows[0]["detail"]["root"] == "sw"
    assert rows[0]["user"]


def test_floor_changes_are_recorded(tmp_path):
    client, _ = _client(tmp_path)
    with client:
        floor_id = client.post("/api/v1/floorplans", json=PLAN).json()["data"]["id"]
        changed = copy.deepcopy(PLAN) | {"name": "New name"}
        assert client.put(f"/api/v1/floorplans/{floor_id}", json=changed).status_code == 200
        assert client.post("/api/v1/floorplans", json={"name": "bad"}).status_code == 400
        assert client.delete(f"/api/v1/floorplans/{floor_id}").status_code == 200
        rows = _log(client)
    assert [r["action"] for r in rows] == ["floorplan_delete", "floorplan_update", "floorplan_create"]
    assert {r["target"] for r in rows} == {floor_id}
    assert rows[1]["detail"] == {"name": "New name", "devices": 1}


def test_a_network_search_is_recorded_once_per_real_scan(tmp_path, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan_lan", lambda: {
        "network": "192.168.1.0/24", "devices": [{"ip": "192.168.1.1"}]})
    client, _ = _client(tmp_path)
    for _ in range(2):                                     # the second reply is reused
        assert client.post("/api/v1/floorplans/lan-scan", json={}).status_code == 200
    (row,) = _log(client)
    assert (row["action"], row["target"], row["detail"]) == (
        "lan_scan", "192.168.1.0/24", {"found": 1})


def test_ai_provider_change_is_recorded_without_the_key(tmp_path, monkeypatch):
    saved = []
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "secrets"))
    # These routes use the process-wide verifier, not the app's.
    monkeypatch.setattr(auth, "_CURRENT_VERIFIER", _StubVerifier())
    monkeypatch.setattr(ai_config, "set_api_key", lambda *a: saved.append(a))
    monkeypatch.setattr(ai_config, "set_active_provider_id", lambda *a: None)
    client, _ = _client(tmp_path)
    reply = client.post("/api/v1/ai/provider",
                        json={"id": "anthropic", "api_key": "sk-secret-value-123"})
    assert reply.status_code == 200, reply.text
    (row,) = _log(client)
    assert (row["action"], row["target"], row["detail"]) == (
        "ai_provider_set", "anthropic", {"has_key": True, "model": "", "activated": True})
    assert saved and "secret-value" not in json.dumps(_log(client))


def test_a_test_email_is_recorded(tmp_path):
    class _Mailer:
        def send_test(self):
            return "auth_failed"

    client, _ = _client(tmp_path)
    client.app.state.mailer = _Mailer()
    client.post("/api/v1/notifications/email/test", json={})
    (row,) = _log(client)
    assert (row["action"], row["detail"]) == ("email_test", {"result": "auth_failed"})


def test_the_action_still_happens_when_the_log_is_down(tmp_path):
    class _Broken(_LabStore):
        def write_audit(self, actor, action, detail=None):
            raise RuntimeError("database gone")

    client, store = _client(tmp_path, store=_Broken())
    incident = store.open_incident("down", ["sw"])
    assert client.post(f"/api/v1/incidents/{incident}/close", json={}).status_code == 200
    assert store.get_incident(incident).status == "closed"
    assert client.get("/api/v1/auditlog").json()["data"]["failures"] == 1


# ── who may read ────────────────────────────────────────────────────────────

def test_the_log_is_live_and_for_it_on_this_machine(tmp_path):
    client, _ = _client(tmp_path)
    assert client.get("/api/v1/auditlog").json()["source"] == "live"
    assert client.get("/api/v1/auditlog",
                      headers={"x-forwarded-for": "1.2.3.4"}).status_code == 403
    signed_out, _ = _client(tmp_path / "b", verifier=_NullVerifier())
    assert signed_out.get("/api/v1/auditlog").status_code == 403


def test_limit_is_bounded(tmp_path):
    client, store = _client(tmp_path)
    for i in range(5):
        store.write_audit("u", f"a{i}", {})
    rows = client.get("/api/v1/auditlog?limit=2").json()["data"]["entries"]
    assert [r["action"] for r in rows] == ["a4", "a3"]
    assert len(client.get("/api/v1/auditlog?limit=-1").json()["data"]["entries"]) == 1


def test_memory_log_is_bounded():
    store = _LabStore()
    for i in range(600):
        store.write_audit("u", f"a{i}", {})
    rows = store.list_audit(1000)
    assert len(rows) == 500 and rows[0].action == "a599"
