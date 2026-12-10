"""The IP overview: the last scan beside the floor plans, what a person says about DHCP, and who may ask."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from floormon.devices.ip_overview import IpOverview, ScanError
from floormon.probes import lan_scan
from floormon.server.ip_api import create_router

T0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
ORIGIN = "http://127.0.0.1:8765"


def seen(last, mac, name=""):
    return {"ip": f"192.168.1.{last}", "mac": mac, "name": name, "gateway": last == 1, "self": False}


def plan(i, name, kind, last):
    return {"id": i, "name": name, "kind": kind, "ip": f"192.168.1.{last}", "room": "r1", "source": "user"}


class World:
    def __init__(self, path=None):
        self.now, self.scans = [T0], []
        self.found = [seen(1, "A4-00-00-00-00-01"), seen(21, "A4-00-00-00-00-21"), seen(50, "A4-00-00-00-00-22"), seen(77, "DA-00-00-00-00-77", "phone.lan"),
                      seen(90, "A4-00-00-00-00-90"), seen(30, "A4-00-00-00-00-30")]
        self.rows = [plan("r", "Router", "router", 1), plan("pc1", "PC 1", "pc", 21), plan("pc2", "PC 2", "pc", 22), plan("plc", "Oven", "pc", 90),
                     plan("p1", "Printer", "printer", 30)]
        self.addresses = {"devices": [{"device_id": "pc2", "mac": "A4-00-00-00-00-22", "finding": None},
                                      {"device_id": "p1", "mac": "A4-00-00-00-00-31", "finding": {"kind": "shared", "expected": "A4-00-00-00-00-31", "found": "A4-00-00-00-00-30"}}]}

        def scan():
            self.scans.append(1)
            return {"network": "192.168.1.0/24", "truncated": False, "devices": self.found}
        self.book = IpOverview(path, lambda: self.rows, addresses=lambda: self.addresses, ot=lambda: {"plc": True}, scan=scan, clock=lambda: self.now[0])


def test_before_a_scan_there_is_nothing():
    assert World().book.view()["rows"] == [] and World().book.view()["scanned_at"] == ""


def test_the_scan_is_put_beside_the_plans():
    w = World()
    assert w.book.scan() == ("192.168.1.0/24", 6)
    view = w.book.view()
    by = {r["host"]: r for r in view["rows"]}
    assert [r["host"] for r in view["rows"]] == [1, 21, 30, 50, 77, 90]
    assert by[1]["state"] == "registered" and by[21]["name"] == "PC 1"
    assert by[50]["state"] == "moved" and by[50]["planned_ip"] == "192.168.1.22" and by[50]["name"] == "PC 2"      # known by its MAC
    assert by[77]["state"] == "unregistered" and by[77]["random"] and by[77]["name"] == "phone.lan"
    assert by[30]["state"] == "dup" and by[30]["also"] == ["a4:00:00:00:00:31"]
    assert view["counts"] == {"used": 6, "free": 248, "unregistered": 1, "dup": 1, "unknown": 6}


def test_the_draft_says_who_would_be_outside_and_control_devices_go_by_their_mark():
    w = World()
    w.book.scan()
    draft = {b["key"]: b for b in w.book.view()["draft"]}
    assert (draft["ot"]["from"], draft["ot"]["inside"], draft["ot"]["total"]) == ("192.168.1.90", 1, 1)
    assert draft["user"]["total"] == 2 and draft["user"]["outside"] == ["PC 1", "PC 2"] and draft["printer"]["inside"] == 1


def test_what_a_person_says_is_kept_by_machine_and_survives_a_restart(tmp_path):
    w = World(tmp_path / "ip.json")
    w.book.scan()
    assert w.book.set_mode("A4-00-00-00-00-21", "static") and not w.book.set_mode("nonsense", "static") and not w.book.set_mode("a4:00:00:00:00:21", "bootp")
    again = World(tmp_path / "ip.json").book.view()
    assert {r["host"]: r["mode"] for r in again["rows"]}[21] == "static" and again["counts"]["unknown"] == 5


def test_a_second_press_within_a_minute_does_not_sweep_again():
    w = World()
    w.book.scan()
    assert w.book.scan() is None and len(w.scans) == 1
    w.now[0] += timedelta(minutes=2)
    assert w.book.scan() and len(w.scans) == 2


def test_a_computer_that_cannot_scan_says_so():
    def no():
        raise lan_scan.LanScanError("not on Windows")
    with pytest.raises(ScanError):
        IpOverview(None, lambda: [], scan=no).scan()


def _client(role, w, host="127.0.0.1"):
    class Verifier:
        def verify(self, request):
            return {"user_id": "u", "role": role} if role else None
    app = FastAPI()
    app.include_router(create_router(overview=w.book, verifier=Verifier(), allowed_origins=frozenset({ORIGIN})))
    return TestClient(app, base_url=ORIGIN, client=(host, 50000))


def test_the_api_is_for_it_on_this_machine_and_writes_need_the_origin():
    w = World()
    it = _client("it_staff", w)
    assert it.post("/api/v1/ip/scan", json={}).status_code == 403 and not w.scans
    done = it.post("/api/v1/ip/scan", json={}, headers={"origin": ORIGIN})
    assert done.status_code == 200 and len(done.json()["data"]["rows"]) == 6
    assert it.post("/api/v1/ip/mode", json={"mac": "a4:00:00:00:00:21", "mode": "dhcp"}, headers={"origin": ORIGIN}).status_code == 200
    assert it.post("/api/v1/ip/mode", json={"mac": 5, "mode": "dhcp"}, headers={"origin": ORIGIN}).status_code == 400
    for client in (_client("dept_member", w), _client(None, w), _client("owner", w, host="192.168.1.50")):
        assert client.get("/api/v1/ip").status_code == 403


def test_the_real_app_has_the_page(tmp_path):
    from tests.floormon.test_monitor_api import _client as real
    assert real(tmp_path).get("/api/v1/ip").json()["data"]["rows"] == []


def test_a_device_on_a_plan_that_did_not_answer_is_not_free_and_still_counts():
    w = World()
    w.rows.append(plan("pc3", "PC 3", "pc", 120))
    w.book.scan()
    view = w.book.view()
    row = {r["host"]: r for r in view["rows"]}[120]
    assert row["silent"] and row["state"] == "registered" and row["mac"] == "" and view["counts"]["free"] == 247
    assert {b["key"]: b for b in view["draft"]}["user"]["total"] == 3
    assert 22 not in {r["host"] for r in view["rows"]}                           # PC 2 answered elsewhere: its old address is not held


def test_other_hardware_at_a_planned_address_is_not_shown_as_that_device_being_fine():
    w = World()
    w.addresses["devices"].append({"device_id": "pc1", "mac": "A4-00-00-00-00-99", "finding": None})
    w.book.scan()
    assert {r["host"]: r for r in w.book.view()["rows"]}[21]["state"] == "changed"


def test_plans_edited_after_the_scan_are_said_and_may_be_scanned_again_at_once():
    w = World()
    w.book.scan()
    assert w.book.view()["plan_changed"] is False
    w.rows[1] = plan("srv", "New server", "server", 21)
    assert w.book.view()["plan_changed"] is True and w.book.scan() is not None and w.book.view()["plan_changed"] is False


def test_a_small_network_gets_no_cut_off_proposal_and_junk_is_not_a_mac():
    w = World()
    w.found = [seen(1, "A4-00-00-00-00-01")]
    w.book._scan = lambda: {"network": "192.168.1.0/25", "truncated": False, "devices": w.found}
    w.book.scan()
    assert w.book.view()["draft"] == [] and not w.book.set_mode(":::::::::::::::::", "static")
