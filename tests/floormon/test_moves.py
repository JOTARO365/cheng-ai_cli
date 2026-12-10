"""
tests/floormon/test_moves.py
----------------------------
Announced moves of equipment.  Devices are stand-ins: nothing is asked on a
network.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_moves.py -q
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import AccountService
from floormon.devices.moves import MoveBook, MoveError
from floormon.server import auth
from floormon.server.app import create_app
from floormon.server.run import _LabStore
from floormon.work import notices

ORIGIN = "http://127.0.0.1:8765"
NOW = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
RANGE = {"id": 3, "name": "ขาย", "dept": "sales", "first": "192.168.2.1", "last": "192.168.2.254"}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "keys-dir"))
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class World:
    def __init__(self, path=None):
        self.clock = Clock()
        self.rows = [{"id": "prn-1", "name": "เครื่องพิมพ์", "room": "บัญชี", "ip": "192.168.1.50",
                      "status": "OK", "source": "user"},
                     {"id": "lab-1", "name": "lab", "room": "", "ip": "", "status": "OK", "source": "lab"}]
        self.elsewhere = ""
        self.ranges = [RANGE]
        self.path = path
        self.book = self.make()

    def make(self):
        return MoveBook(self.path, lambda: self.rows, found_at=lambda i: self.elsewhere,
                        ranges=lambda: self.ranges, clock=self.clock)

    def declare(self, **more):
        wanted = {"device_id": "prn-1", "to_room": "ฝ่ายขาย", "to_dept": "sales", "hours": 4, **more}
        return self.book.declare("boss", wanted["device_id"], wanted["to_room"], wanted["to_dept"],
                                 wanted["hours"])

    def status(self, value):
        self.rows[0]["status"] = value
        return self.book.tick()

    def move(self):
        return self.book.listed()["moves"][0]


def refused(call, *args, **more) -> str:
    with pytest.raises(MoveError) as caught:
        call(*args, **more)
    return caught.value.code


@pytest.mark.parametrize("more, code", [
    ({"device_id": "ghost"}, "unknown_device"), ({"device_id": "lab-1"}, "unknown_device"),
    ({"device_id": 5}, "bad_request"), ({"to_room": ""}, "room_required"), ({"to_room": 5}, "bad_request"),
    ({"to_dept": "x"}, "bad_request"), ({"hours": 0}, "bad_request"), ({"hours": 169}, "bad_request"),
    ({"hours": "4"}, "bad_request"), ({"hours": True}, "bad_request")])
def test_bad_moves(more, code):
    world = World()
    assert refused(world.declare, **more) == code
    assert world.book.listed()["moves"] == []


def test_declared():
    world = World()
    world.declare()
    row = world.move()
    assert (row["state"], row["from_room"], row["to_room"], row["ip_before"]) == (
        "moving", "บัญชี", "ฝ่ายขาย", "192.168.1.50")
    assert "away" not in row and refused(world.declare) == "already_moving"
    assert [d["device_id"] for d in world.book.listed()["devices"]] == ["prn-1"]


def test_back_only_after_it_was_away():
    world = World()
    world.declare()
    assert world.status("OK") == [] and world.move()["state"] == "moving"     # not unplugged yet
    assert world.status("DOWN") == []
    assert world.status("UNKNOWN") == [] and world.move()["state"] == "moving"
    news = world.status("OK")
    assert news == [("move_returned", {"device": "เครื่องพิมพ์", "room": "ฝ่ายขาย", "ip": "192.168.1.50"})]
    assert world.move()["state"] == "returned" and world.status("OK") == []


def test_already_off_when_declared():
    world = World()
    world.rows[0]["status"] = "DOWN"
    world.declare()
    assert [k for k, _ in world.status("WARN")] == ["move_returned"]


def test_found_at_another_address():
    world = World()
    world.declare()
    world.elsewhere = "192.168.2.20"
    news = world.book.tick()
    assert news[0][1]["ip"] == "192.168.2.20"
    row = world.move()
    assert row["state"] == "returned" and row["ip_now"] == "192.168.2.20" and row["ip_check"] == "fits"


def test_overdue_is_told_once_and_can_still_come_back():
    world = World()
    world.declare()
    world.status("DOWN")
    world.clock.now += timedelta(hours=5)
    assert [k for k, _ in world.book.tick()] == ["move_missing"]
    assert world.book.tick() == [] and world.move()["state"] == "missing"
    assert [k for k, _ in world.status("OK")] == ["move_returned"]


@pytest.mark.parametrize("dept, ip, found", [
    ("sales", "192.168.1.50", "outside"), ("sales", "192.168.2.9", "fits"), ("sales", "", "no_address"),
    ("hr", "192.168.1.50", "no_range"), ("", "192.168.1.50", "no_range")])
def test_the_address_against_the_destination(dept, ip, found):
    world = World()
    world.rows[0]["ip"] = ip
    world.declare(to_dept=dept)
    assert world.move()["ip_check"] == found


def test_closing():
    world = World()
    number = world.declare()
    assert refused(world.book.act, "boss", number, "confirm") == "already_decided"      # not back yet
    assert world.book.act("boss", number, "arrived")["state"] == "returned"
    for action in ("arrived", "cancel"):
        assert refused(world.book.act, "boss", number, action) == "already_decided"
    done = world.book.act("ada", number, "confirm")
    assert done["state"] == "confirmed" and done["closed_by"] == "ada"
    assert refused(world.book.act, "boss", number, "confirm") == "already_decided"
    assert refused(world.book.act, "boss", 99, "arrived") == "not_found"
    assert refused(world.book.act, "boss", number, "delete") == "bad_request"
    second = world.declare()
    assert world.book.act("boss", second, "cancel")["state"] == "cancelled"
    world.status("DOWN")
    assert world.status("OK") == []


def test_a_device_taken_off_the_plan_stays_overdue():
    world = World()
    world.declare()
    world.rows.clear()
    world.clock.now += timedelta(hours=5)
    assert [k for k, _ in world.book.tick()] == ["move_missing"]


def test_kept_damaged_and_unsaved(tmp_path):
    path = tmp_path / "m" / "moves.json"
    world = World(path)
    world.declare()
    world.status("DOWN")
    again = world.make()
    world.rows[0]["status"] = "OK"
    assert [k for k, _ in again.tick()] == ["move_returned"]                  # "away" survived
    for content in ("no", "[]", '{"moves": [{}], "next": 1}', '{"moves": 4}'):
        path.write_text(content)
        assert world.make().listed()["moves"] == []
        assert path.with_name("moves.json.unreadable").read_text() == content
    (tmp_path / "file").write_text("x")
    broken = World(tmp_path / "file" / "moves.json")
    assert refused(broken.declare) == "cannot_save" and broken.book.listed()["moves"] == []


def test_nothing_is_told_that_cannot_be_written_down(tmp_path, monkeypatch):
    from floormon.devices import moves as module
    world = World(tmp_path / "moves.json")
    world.declare()
    world.status("DOWN")
    monkeypatch.setattr(module.os, "replace", lambda *a: (_ for _ in ()).throw(OSError()))
    world.rows[0]["status"] = "OK"
    assert refused(world.book.tick) == "cannot_save"
    assert world.move()["state"] == "moving"


@pytest.mark.parametrize("language", ["th", "en"])
def test_the_notices_read_well(language):
    world = World()
    world.declare()
    world.status("DOWN")
    for kind, params in world.status("OK") + [("move_missing", {"device": "d", "room": "r"})]:
        subject, body = notices.render(kind, params, language)
        assert subject != kind and body and "{" not in subject + body


# ── routes ──────────────────────────────────────────────────────────────────

class Site:
    def __init__(self):
        self.accounts = AccountService(MemoryRepo())
        boss = self.accounts.create_first_owner("boss", "Boss", "owner-test-pass-71")
        for name, role in (("sam", "it_staff"), ("mint", "dept_member")):
            self.accounts.create_user(boss, username=name, name=name.title(), role=role, dept="it",
                                      password="staff-test-pass-54")
            self.accounts.repo.update_user(name, must_change=False)
        self.store = _LabStore()
        self.app = create_app(store=self.store, floor_data={"rooms": [], "devices": [], "links": []},
                              accounts=self.accounts, monitoring=True, public_base_url=ORIGIN,
                              allowed_origins=frozenset({ORIGIN}))
        self.world = World()
        self.app.state.moves._rows = lambda: self.world.rows

    def signed(self, name):
        client = TestClient(self.app, base_url=ORIGIN, client=("127.0.0.1", 50000), headers={"origin": ORIGIN})
        password = "owner-test-pass-71" if name == "boss" else "staff-test-pass-54"
        assert client.post("/api/v1/auth/login",
                           json={"username": name, "password": password}).status_code == 200
        return client


PATH = "/api/v1/moves"
WANTED = {"device_id": "prn-1", "to_room": "ฝ่ายขาย", "to_dept": "sales", "hours": 4}


def test_the_whole_way():
    site = Site()
    boss, sam = site.signed("boss"), site.signed("sam")
    site.app.state.ip_plan.save(site.app.state.ip_plan.get()["rev"], {"networks": [{"name": "lan", "cidr": "192.168.2.0/24"}],
                                                                       "ranges": [{"name": "ขาย", "from": "192.168.2.1", "to": "192.168.2.254", "dept": "sales"}]})
    assert sam.post(PATH, json=WANTED).json()["error"]["code"] == "not_an_approver"
    made = boss.post(PATH, json=WANTED).json()["data"]
    row = made["moves"][0]
    assert row["ip_check"] == "outside" and row["range_name"] == "ขาย" and made["can_manage"]
    assert sam.get(PATH).json()["data"]["can_manage"] is False
    assert sam.post(f"{PATH}/{row['id']}", json={"action": "arrived"}).status_code == 403
    assert boss.post(f"{PATH}/{row['id']}", json={"action": "arrived"}).status_code == 200
    done = boss.post(f"{PATH}/{row['id']}", json={"action": "confirm"}).json()["data"]
    assert done["moves"][0]["state"] == "confirmed"
    assert {"move_declare", "move_close"} <= {r.action for r in site.store.list_audit(20)}


def test_the_address_book_tells_where_it_went():
    site = Site()
    book = site.app.state.addresses
    book._book()["findings"]["prn-1"] = {"kind": "moved", "found_ip": "192.168.2.7"}
    assert book.moved_to("prn-1") == "192.168.2.7" and book.moved_to("other") == ""
    book._book()["findings"]["prn-1"] = {"kind": "changed", "found_ip": "192.168.2.7"}
    assert book.moved_to("prn-1") == ""


def test_who_and_from_where():
    site = Site()
    anyone = TestClient(site.app, base_url=ORIGIN, client=("127.0.0.1", 1), headers={"origin": ORIGIN})
    for client in (site.signed("mint"), anyone):
        for reply in (client.get(PATH), client.post(PATH, json=WANTED),
                      client.post(f"{PATH}/1", json={"action": "cancel"})):
            assert reply.status_code in (401, 403)
    boss = site.signed("boss")
    for headers in ({"origin": "https://evil.example"}, {"x-forwarded-for": "1.2.3.4"}):
        assert boss.post(PATH, json=WANTED, headers=headers).status_code == 403
    assert site.app.state.moves.listed()["moves"] == []
