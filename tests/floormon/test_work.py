"""
tests/floormon/test_work.py
---------------------------
Tickets and work orders: the rules, the routes, and PostgreSQL on a throwaway
database (skipped when cheng_pg is not running).  Never touches `cheng`.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_work.py -q
"""
from __future__ import annotations

import json
import socket
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo as AccountRepo
from floormon.accounts.service import AccountService
from floormon.server import auth
from floormon.server.app import create_app
from floormon.server.run import _LabStore
from floormon.work import rules
from floormon.work.repo import MemoryRepo, PgRepo
from floormon.work.service import WorkService

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://127.0.0.1:8765"
NOW = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
FLOOR = {"rooms": [{"id": "r1", "name": "Server room"}],
         "devices": [{"id": "sw-core", "room": "r1", "critical": True},
                     {"id": "ap-1", "room": "r1"}, {"id": "pc-1", "room": "r1"}],
         "links": [{"from": "sw-core", "to": "ap-1"}, {"from": "ap-1", "to": "pc-1"}]}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


class World:
    """A service with devices whose state the test sets and a clock it moves."""

    def __init__(self, repo=None):
        self.now = NOW
        self.status = {"sw-core": "DOWN", "ap-1": "OK", "pc-1": "OK"}
        self.incident_id = str(uuid.uuid4())
        self.service = WorkService(
            repo or MemoryRepo(), devices=self.devices, links=lambda: FLOOR["links"],
            incident=self.incident, clock=lambda: self.now,
            people=lambda: [{"username": "sam", "name": "Sam"}])

    def devices(self):
        return [{"id": i, "name": i, "kind": "", "room": "Server room", "floor": "", "source": "lab",
                 "status": s, "critical": i == "sw-core"} for i, s in self.status.items()]

    def incident(self, incident_id):
        if incident_id != self.incident_id:
            return None
        from types import SimpleNamespace
        return SimpleNamespace(summary="sw-core is down", root_device_id="sw-core",
                               affected=["sw-core", "ap-1"])

    def ticket(self, **data):
        return self.service.open_ticket("boss", {"title": "printer", **data})[0]

    def order(self, **data):
        ticket = self.ticket(**{"device_id": "sw-core", **data})
        return self.service.open_order("boss", ticket["ticket_id"])[0]

    def change(self, order, **data):
        return self.service.change_order("sam", order["wo_id"], {"version": order["version"], **data})[0]


def code(excinfo):
    return excinfo.value.code


# ── rules ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("minutes, state", [(0, "on_time"), (170, "on_time"), (181, "due_soon"),
                                            (240, "due_soon"), (241, "overdue")])
def test_sla_while_open(minutes, state):
    ticket = {"status": "open", "priority": "P2", "due_at": rules.due_at("P2", NOW), "closed_at": None}
    assert rules.sla_state(ticket, NOW + timedelta(minutes=minutes)) == state


def test_sla_when_finished():
    ticket = {"status": "done", "priority": "P1", "due_at": NOW + timedelta(hours=1)}
    late = NOW + timedelta(days=3)
    assert rules.sla_state({**ticket, "closed_at": NOW}, late) == "met"
    assert rules.sla_state({**ticket, "closed_at": late}, late) == "missed"
    assert rules.sla_state({**ticket, "status": "cancelled", "closed_at": late}, late) == "none"


@pytest.mark.parametrize("device, kind, expected", [
    ("sw-core", "", "switch"), ("prn-2", "", "printer"), ("x1", "laptop", "pc"),
    ("x2", "router", "router"), ("kiln", "", "other"), ("ap-1", "phone", "pc")])
def test_which_checklist(device, kind, expected):
    assert rules.device_kind(device, kind) == expected


def test_risky_steps_are_marked_and_every_key_has_words():
    english = json.loads((ROOT / "floormon" / "viewer" / "i18n" / "en.json").read_text(encoding="utf-8"))
    for kind in ("switch", "router", "ap", "pc", "printer", "server", "camera", "other"):
        steps, tools = rules.checklist(kind)
        assert [s["key"] for s in steps if s["risk"]] in ([], ["restart"])
        assert all(f"work.step_{s['key']}" in english for s in steps), kind
        assert all(f"work.tool_{t}" in english for t in tools), kind


def test_impact_follows_the_recorded_links_and_stops_at_loops():
    links = FLOOR["links"] + [{"from": "pc-1", "to": "sw-core"}]
    assert rules.impact(links, "sw-core") == ["ap-1", "pc-1"]
    assert rules.impact(links, "") == []


# ── tickets ─────────────────────────────────────────────────────────────────

def test_a_ticket_gets_a_due_time():
    world = World()
    ticket = world.ticket(priority="P2", assignee="sam")
    assert ticket["status"] == "open" and ticket["sla"] == "on_time"
    assert ticket["due_at"] == NOW + timedelta(hours=4)


@pytest.mark.parametrize("data, expected", [
    ({"title": "  "}, "title_required"), ({"title": "x" * 201}, "too_long"),
    ({"priority": "P0"}, "bad_priority"), ({"assignee": "mallory"}, "unknown_assignee"),
    ({"device_id": "nope"}, "unknown_device"), ({"title": 5}, "bad_request"),
    ({"detail": "a\x00b"}, "bad_request"), ({"incident_id": str(uuid.uuid4())}, "unknown_incident")])
def test_bad_tickets(data, expected):
    world = World()
    with pytest.raises(rules.WorkError) as caught:
        world.service.open_ticket("boss", {"title": "t", **data})
    assert code(caught) == expected


def test_an_incident_has_one_ticket():
    world = World()
    first, created = world.service.open_ticket("boss", {"incident_id": world.incident_id})
    assert created and first["priority"] == "P1" and first["device_id"] == "sw-core"
    assert first["title"] == "sw-core is down" and first["reporter"] == "monitoring"
    again, created = world.service.open_ticket("boss", {"incident_id": world.incident_id})
    assert not created and again["ticket_id"] == first["ticket_id"]
    world.service.change_ticket(first["ticket_id"], {"status": "cancelled"})
    third, created = world.service.open_ticket("boss", {"incident_id": world.incident_id})
    assert created and third["ticket_id"] != first["ticket_id"]
    with pytest.raises(rules.WorkError) as caught:           # the cancelled one cannot return
        world.service.change_ticket(first["ticket_id"], {"status": "open"})
    assert code(caught) == "incident_has_ticket"


def test_priority_moves_the_due_time_from_the_start():
    world = World()
    ticket = world.ticket(priority="P4")
    world.now += timedelta(hours=2)
    after, changed = world.service.change_ticket(ticket["ticket_id"], {"priority": "P1"})
    assert changed == ["priority"] and after["due_at"] == NOW + timedelta(hours=1)
    assert after["sla"] == "overdue"


def test_closing_and_reopening():
    world = World()
    ticket = world.ticket()
    done, _ = world.service.change_ticket(ticket["ticket_id"], {"status": "done"})
    assert done["closed_at"] == NOW and done["sla"] == "met"
    assert world.service.tickets(False) == [] and len(world.service.tickets(True)) == 1
    opened, _ = world.service.change_ticket(ticket["ticket_id"], {"status": "open"})
    assert opened["closed_at"] is None
    assert world.service.change_ticket(ticket["ticket_id"], {"status": "open"})[1] == []


# ── work orders ─────────────────────────────────────────────────────────────

def test_a_work_order_says_where_what_and_who_depends_on_it():
    world = World()
    order = world.order()
    body = order["body"]
    assert body["kind"] == "switch" and body["room"] == "Server room"
    assert body["impact"] == ["ap-1", "pc-1"] and body["reviewed"] is False
    assert order["device_status"] == "DOWN"
    ticket = world.service.tickets(False)[0]
    assert ticket["status"] == "in_progress" and ticket["wo_id"] == order["wo_id"]
    again, created = world.service.open_order("boss", ticket["ticket_id"])
    assert not created and again["wo_id"] == order["wo_id"]
    with pytest.raises(rules.WorkError) as caught:
        world.service.change_ticket(ticket["ticket_id"], {"status": "done"})
    assert code(caught) == "work_order_open"


def test_steps_record_who_and_risky_ones_need_approval():
    world = World()
    order = world.order()
    order = world.change(order, step={"index": 0, "done": True})
    assert order["body"]["steps"][0]["by"] == "sam" and order["version"] == 2
    risky = next(i for i, s in enumerate(order["body"]["steps"]) if s["risk"])
    with pytest.raises(rules.WorkError) as caught:
        world.change(order, step={"index": risky, "done": True})
    assert code(caught) == "approval_needed"
    order = world.change(order, step={"index": risky, "done": True}, confirm=True)
    assert order["body"]["steps"][risky]["done"]
    order = world.change(order, step={"index": risky, "done": False})
    assert order["body"]["steps"][risky]["by"] == ""
    order = world.change(order, add_step="เช็กเบรกเกอร์")
    assert order["body"]["steps"][-1]["text"] == "เช็กเบรกเกอร์"


@pytest.mark.parametrize("data, expected", [
    ({}, "bad_request"), ({"report": "x", "status": "done"}, "bad_request"),
    ({"step": {"index": 99, "done": True}}, "bad_request"),
    ({"step": {"index": True, "done": True}}, "bad_request"),
    ({"step": {"index": 0, "done": "yes"}}, "bad_request"),
    ({"status": "cancelled"}, "bad_status"), ({"status": "gone"}, "bad_status"),
    ({"report": "x" * 4001}, "too_long"), ({"add_step": "  "}, "bad_request")])
def test_bad_changes(data, expected):
    world = World()
    order = world.order()
    with pytest.raises(rules.WorkError) as caught:
        world.change(order, **data)
    assert code(caught) == expected


def test_an_old_copy_cannot_overwrite():
    world = World()
    order = world.order()
    world.change(order, report="first")
    with pytest.raises(rules.WorkError) as caught:
        world.change(order, report="second")
    assert code(caught) == "changed"


def test_finishing_needs_the_device_back_or_a_said_reason():
    world = World()
    order = world.order()
    with pytest.raises(rules.WorkError) as caught:
        world.change(order, status="done")
    assert code(caught) == "device_not_ok"
    with pytest.raises(rules.WorkError) as caught:
        world.change(order, status="done", confirm=True)
    assert code(caught) == "report_needed"
    order = world.change(order, report="รออะไหล่")
    order = world.change(order, status="done", confirm=True)
    assert order["body"]["closed_despite"] == ["steps_left", "device_not_ok"]
    assert world.service.tickets(True)[0]["status"] == "done"
    with pytest.raises(rules.WorkError) as caught:
        world.change(order, report="more")
    assert code(caught) == "order_ended"


def test_a_clean_finish():
    world = World()
    order = world.order()
    for index, step in enumerate(order["body"]["steps"]):
        order = world.change(order, step={"index": index, "done": True}, confirm=step["risk"])
    world.status["sw-core"] = "OK"
    order = world.change(order, status="done")
    assert order["status"] == "done" and order["body"]["closed_despite"] == []


def test_cancelling_a_ticket_cancels_its_order():
    world = World()
    order = world.order()
    world.service.change_ticket(order["ticket_id"], {"status": "cancelled"})
    assert world.service.order(order["wo_id"])["status"] == "cancelled"
    with pytest.raises(rules.WorkError) as caught:
        world.service.open_order("boss", order["ticket_id"])
    assert code(caught) == "ticket_ended"


# ── routes ──────────────────────────────────────────────────────────────────

def _app():
    accounts = AccountService(AccountRepo())
    boss = accounts.create_first_owner("boss", "Boss", "owner-test-pass-71")
    for name, role in (("sam", "it_staff"), ("mint", "dept_member")):
        accounts.create_user(boss, username=name, name=name.title(), role=role, dept="it",
                             password="staff-test-pass-54")
        accounts.repo.update_user(name, must_change=False)
    store = _LabStore()
    store.upsert_device_status("sw-core", "DOWN", NOW, "test")
    incident = store.open_incident("sw-core is down", ["sw-core"], root_device_id="sw-core")
    app = create_app(store=store, floor_data=json.loads(json.dumps(FLOOR)), accounts=accounts,
                     monitoring=True, public_base_url=ORIGIN, allowed_origins=frozenset({ORIGIN}))

    def signed(name):
        client = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000),
                            headers={"origin": ORIGIN})
        password = "owner-test-pass-71" if name == "boss" else "staff-test-pass-54"
        assert client.post("/api/v1/auth/login",
                           json={"username": name, "password": password}).status_code == 200
        return client

    incident_id = str(getattr(incident, "incident_id", incident))
    return signed, store, incident_id


def test_from_incident_to_finished_work_order():
    signed, store, incident_id = _app()
    staff = signed("sam")
    listed = staff.get("/api/v1/tickets").json()
    assert listed["source"] == "live" and listed["data"]["tickets"] == []
    assert {p["username"] for p in listed["data"]["people"]} == {"boss", "sam"}
    assert "sw-core" in {d["id"] for d in listed["data"]["devices"]}
    made = staff.post("/api/v1/tickets", json={"incident_id": incident_id})
    assert made.status_code == 201
    ticket = made.json()["data"]["ticket"]
    assert staff.post("/api/v1/tickets", json={"incident_id": incident_id}).status_code == 200
    reply = staff.post(f"/api/v1/tickets/{ticket['ticket_id']}", json={"assignee": "sam"})
    assert reply.json()["data"]["ticket"]["assignee"] == "sam"
    order = staff.post("/api/v1/workorders",
                       json={"ticket_id": ticket["ticket_id"]}).json()["data"]["workorder"]
    path = f"/api/v1/workorders/{order['wo_id']}"
    assert staff.get(path).json()["data"]["workorder"]["device_status"] == "DOWN"
    refused = staff.post(path, json={"version": 1, "status": "done"})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "device_not_ok"
    staff.post(path, json={"version": 1, "report": "ความลับในบันทึก"})
    done = staff.post(path, json={"version": 2, "status": "done", "confirm": True})
    assert done.json()["data"]["workorder"]["status"] == "done"
    assert staff.get("/api/v1/workorders").json()["data"]["workorders"][0]["status"] == "done"
    log = [(r.action, r.detail) for r in store.list_audit(20)]
    assert {"ticket_create", "ticket_update", "workorder_create", "workorder_update"} <= {a for a, _ in log}
    assert "ความลับในบันทึก" not in json.dumps([d for _, d in log], ensure_ascii=False)


@pytest.mark.parametrize("method, path", [
    ("get", "/api/v1/tickets"), ("post", "/api/v1/tickets"), ("get", "/api/v1/workorders"),
    ("get", "/api/v1/workorders/1"), ("post", "/api/v1/workorders"),
    ("post", "/api/v1/workorders/1"), ("post", "/api/v1/tickets/1")])
def test_only_it_staff(method, path):
    signed, _, _ = _app()
    member = signed("mint")
    assert getattr(member, method)(path).status_code == 403


@pytest.mark.parametrize("headers", [{"origin": "http://evil.example"},
                                     {"x-forwarded-for": "1.2.3.4"}])
def test_writes_only_from_these_pages_here(headers):
    signed, _, _ = _app()
    staff = signed("sam")
    for path in ("/api/v1/tickets", "/api/v1/workorders"):
        assert staff.post(path, headers=headers, json={"title": "x"}).status_code == 403
    assert staff.get("/api/v1/tickets").json()["data"]["tickets"] == []


def test_unknown_numbers_and_bad_bodies():
    signed, _, _ = _app()
    staff = signed("sam")
    assert staff.get("/api/v1/workorders/9").status_code == 404
    assert staff.post("/api/v1/tickets/9", json={"status": "done"}).status_code == 404
    assert staff.post("/api/v1/workorders", json={"ticket_id": "1"}).status_code == 400
    assert staff.post("/api/v1/tickets", content=b"[1]").status_code == 400
    assert staff.get("/api/v1/workorders/abc").status_code in (404, 422)


def test_without_the_tables_the_pages_say_so(monkeypatch):
    monkeypatch.setattr(MemoryRepo, "ready", lambda self: False)
    signed, _, _ = _app()
    staff = signed("sam")
    for path, key in (("/api/v1/tickets", "tickets"), ("/api/v1/workorders", "workorders")):
        data = staff.get(path).json()["data"]
        assert data["ready"] is False and data[key] == []
    reply = staff.post("/api/v1/tickets", json={"title": "x"})
    assert reply.status_code == 503 and reply.json()["error"]["code"] == "db_update_needed"


# ── PostgreSQL ──────────────────────────────────────────────────────────────

def _secret(name):
    path = ROOT / "deploy" / "db" / "secrets" / name
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def _reachable():
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", 5434)) == 0


@pytest.fixture(scope="module")
def databases():
    """(app role DSN with every migration, app role DSN without the ticket one)."""
    superuser, app_role = _secret("pg_superuser_password"), _secret("fm_control_password")
    if not (_reachable() and superuser and app_role):
        pytest.skip("cheng_pg not available")
    import psycopg
    from psycopg.conninfo import make_conninfo

    def dsn(user, password, name):
        return make_conninfo(host="127.0.0.1", port=5434, user=user, password=password, dbname=name)

    names = [f"fm_test_{uuid.uuid4().hex[:12]}" for _ in range(2)]
    files = sorted((ROOT / "floormon" / "store" / "migrations").glob("*.sql"))
    try:
        for name, wanted in zip(names, (files, [f for f in files if "tickets" not in f.name])):
            with psycopg.connect(dsn("postgres", superuser, "postgres"), autocommit=True) as admin:
                admin.execute(f"CREATE DATABASE {name} TEMPLATE template0 ENCODING 'UTF8'")
            with psycopg.connect(dsn("postgres", superuser, name), autocommit=True) as conn:
                for file in wanted:
                    conn.execute(file.read_text(encoding="utf-8"))
        yield tuple(dsn("fm_control", app_role, name) for name in names)
    finally:
        with psycopg.connect(dsn("postgres", superuser, "postgres"), autocommit=True) as admin:
            for name in names:
                admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


@pytest.fixture
def pg(databases):
    from floormon.store.pg_store import PgStore
    opened = []

    def open_store(index=0):
        store = PgStore.from_dsn(databases[index])
        opened.append(store)
        return store

    yield open_store
    for store in opened:
        store.close()


def test_postgres_keeps_the_whole_story(pg):
    world = World(PgRepo(pg().pool))
    first, created = world.service.open_ticket("boss", {"incident_id": world.incident_id})
    assert created and not world.service.open_ticket("boss", {"incident_id": world.incident_id})[1]
    order = world.service.open_order("boss", first["ticket_id"])[0]
    assert not world.service.open_order("boss", first["ticket_id"])[1]
    order = world.change(order, step={"index": 0, "done": True})
    order = world.change(order, report="บันทึกภาษาไทย")
    stale = {**order, "version": 1}
    with pytest.raises(rules.WorkError):
        world.change(stale, report="old")
    world.status["sw-core"] = "OK"
    order = world.change(order, status="done", confirm=True)
    assert order["body"]["report"] == "บันทึกภาษาไทย" and order["version"] == 4
    ticket = world.service.tickets(True)[0]
    assert ticket["status"] == "done" and ticket["closed_at"] is not None
    assert world.service.orders()[0]["steps_done"] == 1


def test_postgres_refuses_duplicates_by_itself(pg):
    from floormon.work.repo import Duplicate
    repo = PgRepo(pg().pool)
    fields = {"title": "t", "detail": "", "reporter": "", "priority": "P3", "status": "open",
              "assignee": "", "device_id": "", "incident_id": "same", "created_at": NOW,
              "created_by": "x", "updated_at": NOW, "due_at": NOW, "closed_at": None}
    row = repo.add_ticket(fields)
    with pytest.raises(Duplicate):
        repo.add_ticket(fields)
    order = {"ticket_id": row["ticket_id"], "status": "open", "body": {}, "created_at": NOW,
             "created_by": "x", "updated_at": NOW, "closed_at": None}
    repo.add_order(order)
    with pytest.raises(Duplicate):
        repo.add_order(order)
    repo.add_ticket({**fields, "incident_id": ""})
    repo.add_ticket({**fields, "incident_id": ""})           # manual tickets never clash


def test_postgres_app_role_cannot_delete(pg):
    import psycopg
    store = pg()
    for table in ("fm_work_order", "fm_ticket"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with store.pool.connection() as conn:
                conn.execute(f"DELETE FROM {table}")


def test_postgres_without_the_migration(pg):
    repo = PgRepo(pg(1).pool)
    assert repo.ready() is False
    with pytest.raises(rules.WorkError, match="db_update_needed"):
        World(repo).service.tickets(False)
