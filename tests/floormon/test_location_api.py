"""T-92 server side: the IT location API and the page at the wall socket on the staff door (no sign-in, no device named)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from floormon.devices.location import LocationBook
from floormon.lan import app as lan_app
from floormon.server.location import create_router

ORIGIN = "http://127.0.0.1:8765"
URL = "https://192.168.1.10:8443"
T0 = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)


class Who:
    def verify(self, request):
        raw = request.headers.get("x-who")
        return {"user_id": raw.split(":")[0], "role": raw.split(":")[1]} if raw else None


def book():
    now = [T0]
    b = LocationBook(None, outlets={"o-12": "room-b"}, rooms=lambda: {"room-a", "room-b"}, clock=lambda: now[0])
    return b, now


def it_client(b):
    app = FastAPI()
    app.include_router(create_router(book=b, verifier=Who(), allowed_origins=frozenset({ORIGIN})))
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))


def head(who):
    return {"x-who": who, "origin": ORIGIN}


def test_it_reads_and_only_an_it_admin_declares_and_confirms():
    b, _ = book()
    c = it_client(b)
    assert c.get("/api/v1/locations").status_code == 403
    assert c.get("/api/v1/locations", headers=head("mint:dept_member")).status_code == 403
    assert c.get("/api/v1/locations", headers=head("sam:it_staff")).status_code == 200
    assert c.post("/api/v1/locations/pc-1/declare", headers=head("sam:it_staff"), json={"room": "room-b"}).status_code == 403
    assert c.post("/api/v1/locations/pc-1/declare", headers={"x-who": "kim:it_admin"}, json={"room": "room-b"}).status_code == 403    # no Origin
    ok = c.post("/api/v1/locations/pc-1/declare", headers=head("kim:it_admin"), json={"room": "room-b", "hours": 4})
    assert ok.status_code == 200 and ok.json()["data"]["source"] == "declared"
    assert c.post("/api/v1/locations/pc-1/declare", headers=head("kim:it_admin"), json={"room": "../x"}).status_code == 400
    assert c.post("/api/v1/locations/pc-1/confirm", headers=head("sam:it_staff"), json={}).status_code == 403
    assert c.post("/api/v1/locations/pc-1/confirm", headers=head("kim:it_admin"), json={}).json()["data"]["confirmed"] is True


def test_a_device_found_without_notice_is_listed_for_it_to_place():
    b, _ = book()
    b.came_back("pc-9")
    c = it_client(b)
    data = c.get("/api/v1/locations", headers=head("sam:it_staff")).json()["data"]
    assert [f["device_id"] for f in data["unlocated"]] == ["pc-9"]
    assert c.post("/api/v1/locations/pc-9/confirm", headers=head("kim:it_admin"), json={"room": "room-a"}).json()["data"]["location_id"] == "room-a"
    assert c.get("/api/v1/locations", headers=head("sam:it_staff")).json()["data"]["unlocated"] == []


def staff_client(b):
    app = lan_app.create_lan_app(repo=None, work=None, base_url=URL, location=b)
    return TestClient(app, base_url=URL, client=("192.168.1.50", 50000), headers={"origin": URL})


def test_the_page_at_the_socket_needs_no_sign_in_lists_no_device_and_answers_in_one_word():
    b, now = book()
    b.came_back("pc-1")
    now[0] = T0 + timedelta(seconds=30)
    c = staff_client(b)
    page = c.get("/loc/o-12")
    assert page.status_code == 200 and "pc-1" not in page.text and "<script src=\"/loc.js\">" in page.text
    assert c.get("/loc.js").status_code == 200
    got = c.post("/api/loc", json={"outlet": "o-12"})
    assert got.status_code == 200 and got.json()["data"] == {"result": "matched"}
    assert "pc-1" not in got.text
    assert c.post("/api/loc", json={"outlet": "nonsense"}).json()["data"] == {"result": "thanks"}
    assert c.post("/api/loc", json={"outlet": 5, "code": ["x"]}).json()["data"] == {"result": "thanks"}


def test_the_socket_report_is_limited_per_address_and_off_when_no_location_book():
    b, _ = book()
    c = staff_client(b)
    codes = [c.post("/api/loc", json={"outlet": "o-12"}).status_code for _ in range(8)]
    assert 429 in codes and codes[0] == 200
    off = TestClient(lan_app.create_lan_app(repo=None, work=None, base_url=URL), base_url=URL, client=("192.168.1.50", 50000), headers={"origin": URL})
    assert off.get("/loc/o-12").status_code == 404 and off.post("/api/loc", json={"outlet": "o-12"}).status_code == 404


def test_a_request_from_outside_the_network_or_with_a_forwarding_header_is_refused():
    b, _ = book()
    app = lan_app.create_lan_app(repo=None, work=None, base_url=URL, location=b)
    far = TestClient(app, base_url=URL, client=("8.8.8.8", 50000), headers={"origin": URL})
    assert far.get("/loc/o-12").status_code == 403
    near = TestClient(app, base_url=URL, client=("192.168.1.50", 50000), headers={"origin": URL, "x-forwarded-for": "8.8.8.8"})
    assert near.get("/loc/o-12").status_code == 403


def test_an_announced_move_opens_its_ticket_in_the_real_work_service_and_no_ticket_means_no_move():           # a move has a ticket
    from floormon.devices.relocation.tickets import MoveTickets
    from floormon.work.repo import MemoryRepo
    from floormon.work.service import WorkService
    work = WorkService(MemoryRepo(), devices=lambda: [{"id": "pc-1", "name": "PC 1", "room": "room-a", "source": "x"}], links=lambda: [], incident=lambda i: None)
    tickets = MoveTickets(work.open_ticket, lambda: work.tickets(False))
    now = [T0]
    b = LocationBook(None, rooms=lambda: {"room-a", "room-b"}, clock=lambda: now[0], ticket_gate=lambda d, r, by: tickets.for_declared_move(d, r, by=by))
    c = it_client(b)
    ok = c.post("/api/v1/locations/pc-1/declare", headers=head("kim:it_admin"), json={"room": "room-b"})
    assert ok.status_code == 200
    rows = work.tickets(False)
    assert len(rows) == 1 and rows[0]["device_id"] == "pc-1" and rows[0]["title"].startswith("[ย้ายเครื่อง]") and rows[0]["created_by"] == "kim"
    c.post("/api/v1/locations/pc-1/declare", headers=head("kim:it_admin"), json={"room": "room-a"})
    assert len(work.tickets(False)) == 1                                                       # the open one is reused
    refused = c.post("/api/v1/locations/ghost/declare", headers=head("kim:it_admin"), json={"room": "room-b"})     # the work service does not know this device
    assert refused.status_code == 409 and b.current("ghost")["source"] == "unknown"
