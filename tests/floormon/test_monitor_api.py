"""
tests/floormon/test_monitor_api.py
----------------------------------
Live monitoring routes (devices, incident history/actions, alert delivery) and
what a hand-closed or acknowledged incident means for the analyzer.
No real database or network.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_monitor_api.py -q
"""
from __future__ import annotations

import copy
import socket
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from floormon.analyzer.engine import Analyzer
from floormon.bus import Bus
from floormon.irc.bot import IRCBot
from floormon.server.app import create_app
from floormon.server.auth import _NullVerifier, _StubVerifier
from floormon.server.run import _LabStore
from floormon.userfloors.model import parse_plan
from floormon.userfloors.monitor import FloorService
from floormon.userfloors.store import FloorStore

ORIGIN = "http://127.0.0.1:8765"
FLOOR = {
    "rooms": [{"id": "r1", "name": "Server room"}],
    "devices": [{"id": "sw-core", "room": "r1", "critical": True},
                {"id": "pc-1", "room": "r1"}],
    "links": [{"from": "sw-core", "to": "pc-1"}],
}
PLAN = {
    "name": "Home",
    "width": 8,
    "height": 6,
    "rooms": [{"name": "Desk", "cells": [[x, y] for y in range(1, 4) for x in range(1, 5)]}],
    "devices": [{"id": "router", "type": "router", "pos": [1, 1], "ip": "192.168.1.1"}],
    "links": [],
}


class _Bot:
    def status(self) -> dict:
        return {"connected": True, "pending": 2}


def _client(tmp_path, store=None, verifier=None, bus=None, irc=False,
            client_host="127.0.0.1") -> TestClient:
    store = store or _LabStore()
    files = FloorStore(tmp_path / "floors")
    files.save("u-0000abcd", parse_plan(PLAN))
    bus = bus or Bus()
    floor_data = copy.deepcopy(FLOOR)       # the floor service adds to this dict
    service = FloorService(files, store=store, bus=bus, floor_data=floor_data)
    app = create_app(
        store=store, bus=bus, floor_data=floor_data, user_floors=service,
        verifier=verifier or _StubVerifier(), allowed_origins=frozenset({ORIGIN}),
        monitoring=True, irc_configured=irc,
    )
    return TestClient(app, base_url=ORIGIN, client=(client_host, 50000))


def _status(store: _LabStore, device_id: str, status: str) -> None:
    store.upsert_device_status(device_id, status, datetime.now(timezone.utc), "")


def _open(store: _LabStore, *devices: str):
    return store.open_incident("down", list(devices), root_device_id=devices[0])


def _post(client: TestClient, path: str, origin: str | None = ORIGIN):
    return client.post(path, json={}, headers={"origin": origin} if origin else {})


# ── devices ─────────────────────────────────────────────────────────────────

def test_devices_are_live_and_include_user_floors(tmp_path):
    store = _LabStore()
    _status(store, "sw-core", "DOWN")
    _status(store, "router", "OK")
    incident = _open(store, "sw-core", "pc-1")
    body = _client(tmp_path, store).get("/api/v1/devices").json()
    assert body["source"] == "live"
    rows = {d["id"]: d for d in body["data"]["devices"]}
    assert rows["router"]["ip"] == "192.168.1.1"
    assert rows["router"]["room"] == "Desk"
    assert rows["router"]["floor_id"] == "u-0000abcd"
    assert rows["router"]["source"] == "user"
    assert rows["router"]["status"] == "OK"
    assert rows["router"]["incident_id"] == ""
    assert rows["sw-core"]["status"] == "DOWN"
    assert rows["sw-core"]["room"] == "Server room"
    assert rows["sw-core"]["incident_id"] == str(incident)
    assert rows["pc-1"]["status"] == "UNKNOWN"     # never probed
    assert len(rows) == 3


def test_a_broken_plan_file_does_not_hide_the_other_devices(tmp_path):
    client = _client(tmp_path)
    broken = tmp_path / "floors" / "u-0000beef"
    broken.mkdir()
    (broken / "plan.json").write_text("{not json", encoding="utf-8")
    rows = client.get("/api/v1/devices").json()["data"]["devices"]
    assert {d["id"] for d in rows} == {"router", "sw-core", "pc-1"}


def test_unreadable_store_answers_with_an_error(tmp_path):
    class _Broken(_LabStore):
        def list_incidents(self, status=None, limit=50):
            raise RuntimeError("database gone")

    client = _client(tmp_path, _Broken())
    for path in ("/api/v1/devices", "/api/v1/incidents/history"):
        response = client.get(path)
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "store_error"
        assert "database gone" not in response.text


# ── who may ask ─────────────────────────────────────────────────────────────

GETS = ("/api/v1/devices", "/api/v1/incidents/history", "/api/v1/notifications")


@pytest.mark.parametrize("path", GETS)
def test_reads_need_a_signed_in_user(tmp_path, path):
    assert _client(tmp_path, verifier=_NullVerifier()).get(path).status_code == 403


@pytest.mark.parametrize("path", GETS)
def test_reads_refuse_other_roles(tmp_path, path):
    class _Staff:
        def verify(self, request):
            return {"user_id": "u", "role": "staff", "dept": "HR", "session_id": "s"}

    assert _client(tmp_path, verifier=_Staff()).get(path).status_code == 403


@pytest.mark.parametrize("path", GETS)
def test_reads_are_local_only(tmp_path, path):
    remote = _client(tmp_path, client_host="192.168.1.50")
    assert remote.get(path).status_code == 403
    tunnel = _client(tmp_path / "t")
    assert tunnel.get(path, headers={"x-forwarded-for": "1.2.3.4"}).status_code == 403


@pytest.mark.parametrize("origin", [None, "http://evil.example"])
def test_actions_need_an_allowed_origin(tmp_path, origin):
    store = _LabStore()
    incident = _open(store, "sw-core")
    client = _client(tmp_path, store)
    for action in ("ack", "close"):
        assert _post(client, f"/api/v1/incidents/{incident}/{action}", origin).status_code == 403
    assert store.get_incident(incident).status == "open"


def test_actions_need_a_signed_in_user(tmp_path):
    store = _LabStore()
    incident = _open(store, "sw-core")
    client = _client(tmp_path, store, verifier=_NullVerifier())
    assert _post(client, f"/api/v1/incidents/{incident}/close").status_code == 403
    assert store.get_incident(incident).status == "open"


# ── incident actions ────────────────────────────────────────────────────────

def test_acknowledge_then_close(tmp_path):
    store, bus = _LabStore(), Bus()
    _status(store, "sw-core", "DOWN")
    incident = _open(store, "sw-core", "pc-1")
    queue = bus.subscribe()
    client = _client(tmp_path, store, bus=bus)

    acked = _post(client, f"/api/v1/incidents/{incident}/ack")
    assert acked.status_code == 200
    row = acked.json()["data"]["incident"]
    assert row["status"] == "acknowledged" and row["acknowledged_at"]
    assert row["down"] == ["sw-core"]
    # still shown as active
    active = client.get("/api/v1/incidents").json()["data"]["incidents"]
    assert [i["status"] for i in active] == ["acknowledged"]
    event = queue.get_nowait()
    assert (event.kind, event.payload["status"]) == ("incident_updated", "acknowledged")

    assert _post(client, f"/api/v1/incidents/{incident}/ack").status_code == 409
    closed = _post(client, f"/api/v1/incidents/{incident}/close")
    assert closed.status_code == 200
    assert closed.json()["data"]["incident"]["closed_at"]
    assert queue.get_nowait().kind == "incident_closed"
    assert client.get("/api/v1/incidents").json()["data"]["incidents"] == []
    assert _post(client, f"/api/v1/incidents/{incident}/close").status_code == 409
    assert queue.empty()


@pytest.mark.parametrize("incident_id", ["nope", str(uuid4())])
def test_unknown_incident_is_404(tmp_path, incident_id):
    client = _client(tmp_path)
    assert _post(client, f"/api/v1/incidents/{incident_id}/ack").status_code == 404


def test_history_has_every_state_newest_first(tmp_path):
    store = _LabStore()
    first = _open(store, "sw-core")
    store.get_incident(first).opened_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    second = _open(store, "pc-1")
    store.update_incident(first, status="closed")
    client = _client(tmp_path, store)
    rows = client.get("/api/v1/incidents/history").json()["data"]["incidents"]
    assert [r["incident_id"] for r in rows] == [str(second), str(first)]
    assert [r["status"] for r in rows] == ["open", "closed"]
    one = client.get("/api/v1/incidents/history?limit=1").json()["data"]["incidents"]
    assert [r["incident_id"] for r in one] == [str(second)]


def test_active_list_says_which_devices_are_still_down(tmp_path):
    store = _LabStore()
    _status(store, "sw-core", "DOWN")
    _status(store, "pc-1", "OK")
    live = _open(store, "sw-core", "pc-1")
    store.update_incident(_open(store, "pc-1"), status="closed")
    client = _client(tmp_path, store)
    url = "/api/v1/incidents/history?state=active"
    rows = client.get(url).json()["data"]["incidents"]
    assert [(r["incident_id"], r["down"]) for r in rows] == [(str(live), ["sw-core"])]


# ── alert delivery ──────────────────────────────────────────────────────────

def test_notifications_without_irc(tmp_path, monkeypatch):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    monkeypatch.setenv("FM_GW_PORT", str(free))
    data = _client(tmp_path).get("/api/v1/notifications").json()["data"]
    assert data["irc"] == {"configured": False, "connected": False, "pending": 0}
    assert data["chat_gateway"] == {"port": free, "listening": False}


def test_notifications_report_the_bot_and_the_gateway(tmp_path, monkeypatch):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        monkeypatch.setenv("FM_GW_PORT", str(listener.getsockname()[1]))
        client = _client(tmp_path, irc=True)
        client.app.state.irc_bot = _Bot()
        data = client.get("/api/v1/notifications").json()["data"]
    assert data["irc"] == {"configured": True, "connected": True, "pending": 2}
    assert data["chat_gateway"]["listening"] is True


def test_a_new_bot_reports_not_connected():
    assert IRCBot(host="127.0.0.1", port=1, password="x").status() == {
        "connected": False, "pending": 0}


# ── analyzer ────────────────────────────────────────────────────────────────

def _event(device_id: str, new: str) -> dict:
    return {"device_id": device_id, "new": new, "since": datetime.now(timezone.utc)}


def _analyzer() -> tuple[Analyzer, _LabStore]:
    store = _LabStore()
    return Analyzer(store, FLOOR), store


def test_closing_by_hand_lets_the_next_failure_alert_again():
    analyzer, store = _analyzer()
    analyzer.process_status_changed(_event("sw-core", "DOWN"))
    (first,) = store.list_incidents()
    store.update_incident(first.incident_id, status="closed")
    assert analyzer.process_status_changed(_event("sw-core", "OK")) == []
    out = analyzer.process_status_changed(_event("sw-core", "DOWN"))
    assert [e["kind"] for e in out] == ["incident_opened"]
    assert len(store.list_incidents(status="open")) == 1


def test_a_child_failing_after_a_manual_close_alerts():
    analyzer, store = _analyzer()
    analyzer.process_status_changed(_event("sw-core", "DOWN"))
    (first,) = store.list_incidents()
    store.update_incident(first.incident_id, status="closed")
    out = analyzer.process_status_changed(_event("pc-1", "DOWN"))
    assert [e["kind"] for e in out] == ["incident_opened"]
    assert out[0]["incident_id"] != str(first.incident_id)


def test_a_lost_device_after_a_manual_close_opens_a_new_incident():
    analyzer, store = _analyzer()
    analyzer.process_status_changed(_event("pc-1", "DOWN"))
    (first,) = store.list_incidents()
    store.update_incident(first.incident_id, status="closed")
    out = analyzer.process_device_lost({"device_id": "pc-1"})
    assert [e["kind"] for e in out] == ["incident_opened"]


def test_hold_window_forgets_a_hand_closed_incident():
    store = _LabStore()
    analyzer = Analyzer(store, FLOOR, correlation_window_sec=5)
    analyzer.process_status_changed(_event("sw-core", "DOWN"))
    analyzer.flush(force=True)
    (first,) = store.list_incidents()
    store.update_incident(first.incident_id, status="closed")
    analyzer.process_status_changed(_event("pc-1", "DOWN"))
    out = analyzer.flush(force=True)
    assert [e["kind"] for e in out] == ["incident_opened"]


def test_an_acknowledged_incident_still_covers_its_devices():
    analyzer, store = _analyzer()
    analyzer.process_status_changed(_event("sw-core", "DOWN"))
    (first,) = store.list_incidents()
    store.update_incident(first.incident_id, status="acknowledged")
    assert not any(e["kind"] == "incident_opened"
                   for e in analyzer.process_status_changed(_event("pc-1", "DOWN")))
    analyzer.process_status_changed(_event("pc-1", "OK"))
    out = analyzer.process_status_changed(_event("sw-core", "OK"))
    assert [e["kind"] for e in out] == ["incident_closed"]
    assert store.get_incident(first.incident_id).status == "closed"


def test_restart_keeps_acknowledged_incidents():
    analyzer, store = _analyzer()
    analyzer.process_status_changed(_event("sw-core", "DOWN"))
    (first,) = store.list_incidents()
    store.update_incident(first.incident_id, status="acknowledged")
    restarted = Analyzer(store, FLOOR)
    restarted.rebuild_cache({"sw-core"})
    assert restarted.process_status_changed(_event("sw-core", "DOWN")) == []
    assert len(store.list_incidents()) == 1


class _RoleVerifier:
    def __init__(self, role):
        self.role = role

    def verify(self, request):
        return {"user_id": "u1", "role": self.role, "dept": "IT", "session_id": "s"}


def _ot_client(role, flags):
    from fastapi import FastAPI
    from floormon.server.monitor_api import create_router
    app = FastAPI()
    app.include_router(create_router(store=_LabStore(), bus=Bus(), floor_data={"rooms": [], "devices": []}, user_floors=None, verifier=_RoleVerifier(role),
                                     allowed_origins=frozenset({ORIGIN}), device_flags=flags))
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))


def _put(client, device, body, origin=ORIGIN):
    return client.put(f"/api/v1/devices/{device}/ot", json=body, headers={"origin": origin})


def test_only_the_owner_and_an_it_admin_can_set_the_ot_flag_and_only_for_a_known_device_with_a_real_boolean():
    from floormon.devices.relocation import Known
    from floormon.devices.relocation.store import MemoryStore
    flags = MemoryStore()
    flags.rows["plc-1"] = Known("plc-1")
    for role in ("it_staff", "dept_member", "guest"):
        assert _put(_ot_client(role, flags), "plc-1", {"ot": True}).status_code == 403
    assert flags.rows["plc-1"].ot is False
    for role in ("owner", "it_admin"):
        assert _put(_ot_client(role, flags), "plc-1", {"ot": True}).status_code == 200 and flags.rows["plc-1"].ot is True
        assert _put(_ot_client(role, flags), "plc-1", {"ot": False}).status_code == 200 and flags.rows["plc-1"].ot is False
    admin = _ot_client("it_admin", flags)
    assert _put(admin, "nobody", {"ot": True}).status_code == 404
    assert _put(admin, "plc-1", {"ot": "yes"}).status_code == 400 and _put(admin, "plc-1", {"ot": 1}).status_code == 400 and _put(admin, "plc-1", {}).status_code == 400
    assert _put(admin, "plc-1", {"ot": True}, origin="http://evil.example").status_code == 403
    assert _put(_ot_client("it_admin", None), "plc-1", {"ot": True}).status_code == 503


class _UserVerifier(_RoleVerifier):
    def __init__(self, role, user):
        self.role, self.user = role, user

    def verify(self, request):
        return {"user_id": self.user, "role": self.role, "dept": "IT", "session_id": "s"}


def _mac_client(role, user, flags, roles=None):
    from fastapi import FastAPI
    from floormon.server.monitor_api import create_router
    app = FastAPI()
    app.include_router(create_router(store=_LabStore(), bus=Bus(), floor_data={"rooms": [], "devices": []}, user_floors=None, verifier=_UserVerifier(role, user),
                                     allowed_origins=frozenset({ORIGIN}), device_flags=flags, role_of=(roles or {}).get))
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))


def test_only_the_owner_or_a_granted_it_account_can_confirm_or_clear_a_mac_and_only_the_owner_grants():
    from floormon.devices.relocation import Known
    from floormon.devices.relocation.store import MemoryStore
    flags, mac = MemoryStore(), "a4:bb:cc:00:00:01"
    flags.rows["pc-1"] = Known("pc-1")
    assert flags.set_mac("pc-1", mac)
    roles = {"boss": "owner", "ann": "it_admin", "bob": "it_staff", "cat": "dept_member"}
    who = lambda user: _mac_client(roles[user], user, flags, roles)
    headers = {"origin": ORIGIN}
    act = lambda user, action, value=mac: who(user).post(f"/api/v1/devices/pc-1/mac/{action}", json={"mac": value}, headers=headers).status_code

    seen = who("ann").get("/api/v1/devices/macs").json()
    assert seen["data"]["devices"]["pc-1"]["mac"] == mac and seen["data"]["can_manage"] is False     # an IT admin sees it but was not granted
    assert who("cat").get("/api/v1/devices/macs").status_code == 403
    assert act("ann", "clear") == 403 and act("bob", "confirm") == 403 and act("cat", "confirm") == 403
    assert act("boss", "confirm") == 200 and flags.mac_meta["pc-1"]["confirmed_by"] == "boss"

    grant = lambda by, name, value=True: who(by).put(f"/api/v1/rights/mac/{name}", json={"granted": value}, headers=headers).status_code
    assert grant("ann", "ann") == 403 and grant("boss", "cat") == 400 and grant("boss", "nobody") == 400
    assert grant("boss", "bob") == 200
    assert act("bob", "confirm", "a4:bb:cc:00:00:02") == 409 and act("bob", "clear", "a4:bb:cc:00:00:02") == 409     # looking at an old MAC
    assert act("bob", "clear") == 200 and flags.rows["pc-1"].mac == ""
    assert grant("boss", "bob", False) == 200
    flags.set_mac("pc-1", mac)
    assert act("bob", "clear") == 403
    assert act("boss", "clear", "") == 400


def test_the_ip_plan_right_is_separate_from_the_mac_right():
    from fastapi import FastAPI
    from floormon.devices.relocation.store import MemoryStore as _Flags
    from floormon.server.monitor_api import create_router
    flags = _Flags()
    app = FastAPI()
    app.include_router(create_router(store=_LabStore(), bus=Bus(), floor_data={"rooms": [], "devices": []}, user_floors=None, verifier=_UserVerifier("owner", "boss"),
                                     allowed_origins=frozenset({ORIGIN}), device_flags=flags, role_of=lambda name: "it_staff"))
    client = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000), headers={"origin": ORIGIN})
    assert client.put("/api/v1/rights/ip/bob", json={"granted": True}).status_code == 200
    assert list(flags.granted("ip.manage")) == ["bob"] and flags.granted() == {}
    assert client.get("/api/v1/rights/ip").json()["data"]["granted"] == {"bob": "boss"}
    assert client.get("/api/v1/rights/everything").status_code == 404
