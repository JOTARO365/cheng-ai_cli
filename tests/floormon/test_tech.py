"""
tests/floormon/test_tech.py
---------------------------
The field page on the staff door (IT staff only, off until chosen) and the QR
codes that open it.  No port is opened.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_tech.py -q
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import AccountService
from floormon.lan import app as lan_app
from floormon.lan.parts import chosen
from floormon.server import auth, qr_api
from floormon.server.app import create_app
from floormon.server.run import _LabStore

ORIGIN = "http://127.0.0.1:8765"
DOOR = "https://192.168.1.10:8443"
PASSWORD = "staff-test-pass-54"
OWNER_PW = "owner-test-pass-71"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "keys-dir"))
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


class Site:
    def __init__(self, parts=None):
        self.accounts = AccountService(MemoryRepo())
        boss = self.accounts.create_first_owner("boss", "Boss", OWNER_PW)
        for name, role in (("sam", "it_staff"), ("ada", "it_admin"), ("mint", "dept_member")):
            self.accounts.create_user(boss, username=name, name=name.title(), role=role, dept="it",
                                      password=PASSWORD)
            self.accounts.repo.update_user(name, must_change=False)
        self.store = _LabStore()
        floor = {"rooms": [{"id": "r1", "name": "บัญชี"}],
                 "devices": [{"id": "sw-1", "room": "r1"}], "links": []}
        self.app = create_app(store=self.store, floor_data=floor, accounts=self.accounts,
                              monitoring=True, public_base_url=ORIGIN,
                              allowed_origins=frozenset({ORIGIN}))
        self.work = self.app.state.work
        ticket = self.work.open_ticket("sam", {"title": "กระดาษติด", "device_id": "sw-1"})[0]
        self.wo = self.work.open_order("sam", ticket["ticket_id"])[0]["wo_id"]
        self.parts = parts if parts is not None else chosen({"tech": True})
        self.door = lan_app.create_lan_app(
            repo=self.accounts.repo, work=self.work, base_url=DOOR, parts=lambda: self.parts,
            audit=self.app.state.audit if hasattr(self.app.state, "audit") else None)

    def phone(self, name="sam"):
        client = TestClient(self.door, base_url=DOOR, client=("192.168.1.60", 1), headers={"origin": DOOR})
        if name:
            reply = client.post("/api/tech/login", json={"username": name,
                                                          "password": OWNER_PW if name == "boss" else PASSWORD})
            assert reply.status_code == 200, reply.text
        return client

    def order(self, client):
        return client.get(f"/api/tech/orders/{self.wo}").json()["data"]["order"]


def error(reply):
    return reply.json()["error"]["code"]


PATHS = ("/api/tech/me", "/api/tech/orders", "/api/tech/orders/1", "/api/tech/devices/sw-1")


# ── who gets in ─────────────────────────────────────────────────────────────

def test_off_until_chosen():
    site = Site(chosen({}))
    client = site.phone(None)
    for path in PATHS:
        assert error(client.get(path)) == "part_off"
    assert error(client.post("/api/tech/login", json={"username": "sam", "password": PASSWORD})) == "part_off"


@pytest.mark.parametrize("name", ["sam", "ada"])
def test_it_staff_and_administrators(name):
    assert Site().phone(name).get("/api/tech/me").json()["data"]["username"] == name


@pytest.mark.parametrize("name, password", [("boss", OWNER_PW), ("mint", PASSWORD), ("sam", "wrong-password-x"),
                                            ("ghost", PASSWORD)])
def test_the_owner_staff_and_strangers_stay_out(name, password):
    client = Site().phone(None)
    reply = client.post("/api/tech/login", json={"username": name, "password": password})
    assert reply.status_code == 401
    assert client.get("/api/tech/me").status_code == 401


def test_the_two_sign_ins_do_not_open_each_other():
    site = Site()
    tech = site.phone("sam")
    for path in ("/api/me", "/api/tickets", "/api/news"):
        assert tech.get(path).status_code == 401
    staff = site.phone(None)
    staff.post("/api/login", json={"username": "mint", "password": PASSWORD})
    assert staff.get("/api/me").status_code == 200
    for path in PATHS:
        assert staff.get(path).status_code == 401
    # Even a staff cookie value put under the field page's name is not IT.
    moved = site.phone(None)
    moved.cookies.set("__Host-fm_tech", staff.cookies.get("__Host-fm_staff"))
    assert moved.get("/api/tech/me").status_code == 401


def test_switching_the_part_off_stops_those_signed_in():
    site = Site()
    client = site.phone()
    site.parts = chosen({})
    assert error(client.get("/api/tech/orders")) == "part_off"


def test_a_temporary_password_waits_for_the_server_computer():
    site = Site()
    client = site.phone()
    site.accounts.repo.update_user("sam", must_change=True)
    assert error(client.get("/api/tech/orders")) == "must_change"


def test_signing_out():
    client = Site().phone()
    assert client.post("/api/tech/logout", json={}).status_code == 200
    assert client.get("/api/tech/me").status_code == 401


def test_guessing_is_limited():
    client = Site().phone(None)
    codes = [client.post("/api/tech/login", json={"username": "sam", "password": "x" * 12}).status_code
             for _ in range(lan_app.PER_ADDRESS + 3)]
    assert codes[-1] == 429


@pytest.mark.parametrize("headers, peer", [({"origin": "https://evil.example"}, "192.168.1.60"),
                                           ({"origin": DOOR}, "8.8.8.8"),
                                           ({"origin": DOOR, "x-forwarded-for": "1.2.3.4"}, "192.168.1.60")])
def test_from_elsewhere(headers, peer):
    site = Site()
    client = TestClient(site.door, base_url=DOOR, client=(peer, 1), headers=headers)
    reply = client.post("/api/tech/login", json={"username": "sam", "password": PASSWORD})
    assert reply.status_code == 403


def test_the_page_is_served_and_nothing_else_of_the_server():
    client = Site().phone(None)
    assert "tech.js" in client.get("/tech").text and client.get("/tech.js").status_code == 200
    signed = Site().phone()
    for path in ("/api/v1/workorders", "/api/v1/approvals", "/api/v1/auth/me", "/viewer/app.html"):
        assert signed.get(path).status_code == 404


# ── the work ────────────────────────────────────────────────────────────────

def test_open_orders_mine_first():
    site = Site()
    other = site.work.open_ticket("sam", {"title": "อื่น"})[0]
    second = site.work.open_order("sam", other["ticket_id"])[0]["wo_id"]
    site.work.change_ticket(other["ticket_id"], {"assignee": ""})
    found = site.phone().get("/api/tech/orders").json()["data"]["orders"]
    assert [o["wo_id"] for o in found] == [second, site.wo]


def test_one_order():
    site = Site()
    order = site.order(site.phone())
    assert order["title"] == "กระดาษติด" and order["steps"] and order["version"] and not order["ended"]
    assert set(order) == {"wo_id", "ticket_id", "status", "version", "ended", "title", "assignee",
                          "device_id", "kind", "room", "floor", "steps", "tools", "impact", "report",
                          "device_status", "approvals_on", "approvals"}


def change(client, site, **body):
    order = site.order(client)
    return client.post(f"/api/tech/orders/{site.wo}", json={"version": order["version"], **body})


def test_steps_notes_and_status():
    site = Site()
    client = site.phone()
    safe = next(i for i, s in enumerate(site.order(client)["steps"]) if not s["risk"])
    done = change(client, site, step={"index": safe, "done": True}).json()["data"]["order"]
    assert done["steps"][safe]["done"] and done["steps"][safe]["by"] == "sam"
    assert change(client, site, report="เปลี่ยนลูกกลิ้ง").json()["data"]["order"]["report"] == "เปลี่ยนลูกกลิ้ง"
    assert change(client, site, status="on_site").json()["data"]["order"]["status"] == "on_site"
    rows = [r for r in site.store.list_audit(20) if r.action == "workorder_update"]
    if rows:
        assert all(r.detail.get("door") == "lan" for r in rows)


def test_a_risky_step_cannot_be_forced_from_the_phone():
    site = Site()
    client = site.phone()
    risk = next(i for i, s in enumerate(site.order(client)["steps"]) if s["risk"])
    for extra in ({}, {"confirm": True}):
        reply = change(client, site, step={"index": risk, "done": True}, **extra)
        assert error(reply) == "approval_needed"
    asked = client.post(f"/api/tech/orders/{site.wo}/approval", json={"step_index": risk, "reason": "ต้องรีบูต"})
    assert asked.json()["data"]["order"]["approvals"][str(risk)] == "pending"
    assert error(client.post(f"/api/tech/orders/{site.wo}/approval", json={"step_index": risk})) == "already_requested"
    assert client.post("/api/tech/approvals/1/decision", json={"decision": "approve"}).status_code == 404
    row = site.work.approvals("boss", "owner", True)[0]
    site.work.decide("boss", "owner", True, row["approval_id"], "approve", "")
    assert change(client, site, step={"index": risk, "done": True}).status_code == 200


def test_closing_needs_the_same_checks():
    site = Site()
    client = site.phone()
    assert error(change(client, site, status="done")) in ("steps_left", "device_not_ok")
    assert error(change(client, site, status="done", confirm=True)) == "report_needed"
    change(client, site, report="ปิดทั้งที่ยังไม่ครบ")
    done = change(client, site, status="done", confirm=True).json()["data"]["order"]
    assert done["ended"] and error(change(client, site, report="x")) == "order_ended"


@pytest.mark.parametrize("body, code", [
    ({"version": 999, "status": "on_site"}, "changed"), ({"status": "cancelled"}, "bad_status"),
    ({"add_step": "ใหม่"}, "bad_request"), ({}, "bad_request")])
def test_what_the_phone_cannot_do(body, code):
    site = Site()
    client = site.phone()
    wanted = {"version": site.order(client)["version"], **body}
    assert error(client.post(f"/api/tech/orders/{site.wo}", json=wanted)) == code


def test_a_device():
    site = Site()
    book = site.app.state.knowledge
    done = {"ticket_id": 9, "title": "เคยติด", "status": "done", "priority": "P3", "device_id": "sw-1",
            "created_at": None, "closed_at": None}
    book.add_case("sam", done, "DRAFT-CANARY", None)
    book.add_case("sam", {**done, "ticket_id": 10}, "ล้างลูกกลิ้ง", None)
    book.review_case("boss", 2, True)
    client = site.phone()
    reply = client.get("/api/tech/devices/sw-1")
    data = reply.json()["data"]
    assert data["device"]["id"] == "sw-1" and [o["wo_id"] for o in data["orders"]] == [site.wo]
    assert [c["resolution"] for c in data["cases"]] == ["ล้างลูกกลิ้ง"] and "DRAFT-CANARY" not in reply.text
    assert error(client.get("/api/tech/devices/ghost")) == "not_found"
    assert error(client.get("/api/tech/orders/999")) == "not_found"


# ── QR codes ────────────────────────────────────────────────────────────────

class Door:
    def __init__(self, running=True, tech=True):
        self.running, self.tech = running, tech

    def state(self):
        return {"running": self.running, "url": "https://192.168.1.10:8443" if self.running else "",
                "parts": chosen({"tech": self.tech})}


def signed(site, name="sam"):
    client = TestClient(site.app, base_url=ORIGIN, client=("127.0.0.1", 50000), headers={"origin": ORIGIN})
    password = OWNER_PW if name == "boss" else PASSWORD
    assert client.post("/api/v1/auth/login", json={"username": name, "password": password}).status_code == 200
    return client


@pytest.mark.parametrize("door, why", [(None, "door_shut"), (Door(running=False), "door_shut"),
                                       (Door(tech=False), "part_off")])
def test_no_code_while_the_page_cannot_be_reached(door, why):
    site = Site()
    site.app.state.lan = door
    client = signed(site)
    assert client.get("/api/v1/qr").json()["data"] == {"available": False, "reason": why, "page": ""}
    assert error(client.get(f"/api/v1/qr/order/{site.wo}.svg")) == why


def test_a_code_holds_only_the_page_and_what_to_show(monkeypatch):
    site = Site()
    site.app.state.lan = Door()
    client = signed(site)
    wanted = []
    monkeypatch.setattr(qr_api, "svg", lambda text: wanted.append(text) or b"<svg/>")
    assert client.get("/api/v1/qr").json()["data"]["page"] == "https://192.168.1.10:8443/tech"
    reply = client.get(f"/api/v1/qr/order/{site.wo}.svg")
    assert reply.headers["content-type"].startswith("image/svg+xml") and reply.headers["cache-control"] == "no-store"
    assert client.get("/api/v1/qr/device/sw-1.svg").status_code == 200
    assert wanted == [f"https://192.168.1.10:8443/tech#wo={site.wo}", "https://192.168.1.10:8443/tech#d=sw-1"]
    for path in ("/api/v1/qr/device/ghost.svg", "/api/v1/qr/device/SW%201.svg", "/api/v1/qr/order/0.svg"):
        assert client.get(path).status_code == 404


def test_the_picture_is_a_real_code():
    made = qr_api.svg("https://192.168.1.10:8443/tech#wo=1")
    assert made.startswith(b"<?xml") and b"<svg" in made and b"<script" not in made


def test_codes_are_for_it_on_this_machine():
    site = Site()
    site.app.state.lan = Door()
    anyone = TestClient(site.app, base_url=ORIGIN, client=("127.0.0.1", 1))
    for client in (signed(site, "mint"), anyone):
        assert client.get("/api/v1/qr/device/sw-1.svg").status_code in (401, 403)
    assert signed(site).get("/api/v1/qr", headers={"x-forwarded-for": "1.2.3.4"}).status_code == 403


def test_every_checklist_step_and_tool_has_a_name_on_the_phone():
    from pathlib import Path

    from floormon.work import rules
    script = (Path(__file__).resolve().parents[2] / "floormon" / "lan" / "web" / "tech.js").read_text(encoding="utf-8")
    line = next(x for x in script.splitlines() if x.strip().startswith("const NAMES = "))
    names = json.loads(line.split("=", 1)[1].strip().rstrip(";"))
    for kind in [*rules._CHECKLISTS, "other"]:
        steps, tools = rules.checklist(kind)
        for language in ("th", "en"):
            assert not [s["key"] for s in steps if "step_" + s["key"] not in names[language]], (kind, language)
            assert not [t for t in tools if "tool_" + t not in names[language]], (kind, language)
