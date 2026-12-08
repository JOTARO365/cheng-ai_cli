"""
tests/floormon/test_remote.py
-----------------------------
Approved work on staff computers: the runbook list, registration, approval, how
work is handed out, both sets of routes, and the real agent script run by
Windows PowerShell against a server on 127.0.0.1.  Nothing on this computer is
changed: the agent runs in dry-run mode, except for the read-only check and for
harmless stand-in scripts.  PostgreSQL parts use throwaway databases and are
skipped when cheng_pg is not running.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_remote.py -q
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient

from floormon import launch
from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo as AccountRepo
from floormon.accounts.service import AccountService
from floormon.lan import app as lan_app
from floormon.remote import catalogue
from floormon.remote import repo as remote_repo
from floormon.remote.service import RemoteService
from floormon.server import auth
from floormon.server.app import create_app
from floormon.server.run import _LabStore
from floormon.work import notices
from floormon.work.repo import MemoryRepo, PgRepo
from floormon.work.rules import WorkError
from floormon.work.service import WorkService

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://127.0.0.1:8765"
URL = "https://192.168.1.10:8443"
NOW = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


def code(call, *args, **more) -> str:
    with pytest.raises(WorkError) as caught:
        call(*args, **more)
    return caught.value.code


# ── the list ────────────────────────────────────────────────────────────────

def test_every_listed_runbook_is_there_and_hashed_as_it_lies():
    found = {r["id"]: r for r in catalogue.listed()}
    assert set(found) == set(catalogue.RUNBOOKS)
    assert {p.stem for p in catalogue.FOLDER.glob("*")} == set(catalogue.RUNBOOKS)
    for name, runbook in found.items():
        raw = (catalogue.FOLDER / f"{name}.ps1").read_bytes()
        assert runbook["sha256"] == hashlib.sha256(raw).hexdigest()
        assert b"\r\n" not in raw and max(raw) < 128
        assert runbook["disturbs"] in ("nothing", "service", "work")
        assert "param(" not in runbook["script"].lower()          # nothing is filled in


@pytest.mark.parametrize("name", [None, 5, "", "win_format", "../agent/install", "win_flush_dns.ps1",
                                  "WIN_FLUSH_DNS", ["win_flush_dns"]])
def test_nothing_else_can_be_read(name):
    assert catalogue.read(name) is None


# ── the service ─────────────────────────────────────────────────────────────

class World:
    def __init__(self, work_repo=None, repo=None, approvers=("boss",)):
        self.now = NOW
        self.approvers = set(approvers)
        self.work = WorkService(
            work_repo or MemoryRepo(), devices=lambda: [], links=lambda: [],
            incident=lambda i: None, clock=lambda: self.now, approvers=lambda: self.approvers)
        self.remote = RemoteService(repo or remote_repo.MemoryRepo(), self.work)

    def ticket(self, title="printer"):
        return self.work.report("mint", "Mint", {"title": title})["ticket_id"]

    def computer(self, name="PC-1"):
        """(row as the agent sees it, its key)."""
        shown, secret = self.remote.add_computer("boss", name)
        token, _ = self.remote.enroll(secret, name.lower())
        return self.remote.agent(token), token

    def ask(self, ticket, computer, runbook="win_flush_dns", who="sam"):
        return self.remote.request(who, ticket, computer["computer_id"], runbook, "stuck")

    def approve(self, job, who="boss", role="owner", fresh=False, what="approve"):
        return self.remote.decide(who, role, fresh, job["job_id"], what, "")

    def seen(self, computer):
        return self.remote.repo.get_computer(computer["computer_id"])

    def take(self, computer):
        return self.remote.next_job(self.seen(computer))

    def status(self, job):
        return self.remote.repo.get_job(job["job_id"])["status"]


def test_registering_works_once():
    world = World()
    shown, secret = world.remote.add_computer("boss", "  PC บัญชี  ")
    assert shown["name"] == "PC บัญชี" and not shown["enrolled"] and shown["code_waiting"]
    token, after = world.remote.enroll(secret, "PC-ACC\x00\n")
    assert after["enrolled"] and after["hostname"] == "PC-ACC"
    row = world.remote.agent(token)
    assert token not in json.dumps(row, default=str) and secret not in json.dumps(row, default=str)
    assert code(world.remote.enroll, secret, "again") == "code_invalid"
    listed = world.remote.computers()[0]
    assert not {"token_hash", "code_hash"} & set(listed)


@pytest.mark.parametrize("secret", [None, 5, "", "short", "x" * 24, "x" * 500])
def test_unknown_codes(secret):
    world = World()
    world.remote.add_computer("boss", "PC-1")
    assert code(world.remote.enroll, secret, "h") == "code_invalid"


def test_a_code_lapses_and_a_name_is_used_once():
    world = World()
    _, secret = world.remote.add_computer("boss", "PC-1")
    assert code(world.remote.add_computer, "boss", "pc-1") == "name_taken"
    world.now += timedelta(hours=25)
    assert code(world.remote.enroll, secret, "h") == "code_invalid"
    assert world.remote.computers()[0]["code_waiting"] is False


@pytest.mark.parametrize("name, expected", [("", "title_required"), (None, "title_required"),
                                            ("x" * 61, "too_long"), (5, "bad_request")])
def test_bad_names(name, expected):
    assert code(World().remote.add_computer, "boss", name) == expected


@pytest.mark.parametrize("token", [None, "", "short", "x" * 43, 5, "x" * 500])
def test_unknown_keys(token):
    world = World()
    world.computer()
    assert code(world.remote.agent, token) == "unauthorized"


def test_a_new_code_or_removal_ends_the_old_key_and_what_waits():
    world = World()
    computer, token = world.computer()
    job = world.ask(world.ticket(), computer)
    world.approve(job)
    _, secret = world.remote.new_code(computer["computer_id"])
    assert code(world.remote.agent, token) == "unauthorized"
    assert world.status(job) == "cancelled"
    token, _ = world.remote.enroll(secret, "h")
    job = world.ask(world.ticket("two"), computer)
    world.remote.revoke(computer["computer_id"])
    assert code(world.remote.agent, token) == "unauthorized" and world.status(job) == "cancelled"
    assert world.remote.computers() == []
    assert code(world.ask, world.ticket("three"), computer) == "unknown_computer"
    assert world.remote.add_computer("boss", "PC-1")               # the name is free again


def test_a_request_keeps_exactly_what_will_run():
    world = World()
    computer, _ = world.computer()
    job = world.ask(world.ticket(), computer, "win_clear_print_queue")
    runbook = catalogue.read("win_clear_print_queue")
    assert job["script"] == runbook["script"] and job["sha256"] == runbook["sha256"]
    assert job["status"] == "pending" and job["computer"] == "PC-1" and job["disturbs"] == "work"
    assert job["title"] == "printer"


@pytest.mark.parametrize("change, expected", [
    ({"ticket": 99}, "not_found"), ({"computer": 99}, "unknown_computer"),
    ({"computer": "1"}, "bad_request"), ({"runbook": "format_disk"}, "unknown_runbook"),
    ({"runbook": None}, "unknown_runbook"), ({"reason": "x" * 501}, "too_long")])
def test_bad_requests(change, expected):
    world = World()
    computer, _ = world.computer()
    args = {"ticket": world.ticket(), "computer": computer["computer_id"],
            "runbook": "win_flush_dns", "reason": "", **change}
    assert code(world.remote.request, "sam", args["ticket"], args["computer"], args["runbook"],
                args["reason"]) == expected


def test_not_before_installation_not_twice_not_on_a_closed_ticket():
    world = World()
    shown, _ = world.remote.add_computer("boss", "PC-2")
    ticket = world.ticket()
    assert code(world.ask, ticket, shown) == "not_installed"
    computer, _ = world.computer()
    world.ask(ticket, computer)
    assert code(world.ask, ticket, computer) == "already_requested"
    world.work.change_ticket(ticket, {"status": "done"})
    assert code(world.ask, ticket, computer, "win_restart_spooler") == "ticket_ended"


def test_a_ticket_cannot_pile_up_work():
    world = World()
    ticket = world.ticket()
    computers = [world.computer(f"PC-{n}")[0] for n in range(6)]
    for computer in computers[:5]:
        world.ask(ticket, computer)
    assert code(world.ask, ticket, computers[5]) == "too_many"


@pytest.mark.parametrize("who, role", [("sam", "it_staff"), ("mint", "dept_member"), ("x", "guest")])
def test_only_approvers_approve(who, role):
    world = World()
    computer, _ = world.computer()
    job = world.ask(world.ticket(), computer)
    assert code(world.approve, job, who, role, True) == "not_an_approver"
    assert world.status(job) == "pending"


def test_ones_own_request():
    world = World(approvers=("boss", "ada"))
    computer, _ = world.computer()
    job = world.ask(world.ticket(), computer, who="boss")
    assert code(world.approve, job, "boss", "owner", True) == "self_not_allowed"
    assert world.approve(job, "ada", "it_admin")["self_approved"] is False
    alone = World()
    computer, _ = alone.computer()
    job = alone.ask(alone.ticket(), computer, who="boss")
    assert code(alone.approve, job) == "sign_in_again"
    assert alone.approve(job, fresh=True)["self_approved"] is True


def test_nothing_runs_without_an_approval():
    world = World()
    computer, _ = world.computer()
    job = world.ask(world.ticket(), computer)
    assert world.take(computer) is None
    world.approve(job, what="reject")
    assert world.take(computer) is None
    assert code(world.approve, job) == "already_decided"


def test_approved_work_is_taken_once():
    world = World()
    computer, _ = world.computer()
    ticket = world.ticket()
    job = world.approve(world.ask(ticket, computer))
    assert world.work.repo.get_ticket(ticket)["status"] == "in_progress"
    taken = world.take(computer)
    assert taken == {"id": job["job_id"], "runbook": "win_flush_dns", "sha256": job["sha256"]}
    assert world.status(job) == "running" and world.take(computer) is None
    done = world.remote.report(world.seen(computer), job["job_id"], 0, "ok\x00 fine", False)
    assert done["status"] == "done" and done["output"] == "ok  fine" and done["exit_code"] == 0
    assert world.take(computer) is None
    assert code(world.remote.report, world.seen(computer), job["job_id"], 0, "", False) == "changed"


def test_one_at_a_time_oldest_first():
    world = World()
    computer, _ = world.computer()
    ticket = world.ticket()
    first = world.approve(world.ask(ticket, computer, "win_flush_dns"))
    second = world.approve(world.ask(ticket, computer, "win_restart_spooler"))
    assert world.take(computer)["id"] == first["job_id"]
    assert world.take(computer) is None
    world.remote.report(world.seen(computer), first["job_id"], 0, "", False)
    assert world.take(computer)["id"] == second["job_id"]


def test_another_computer_gets_nothing_and_reports_nothing():
    world = World()
    mine, _ = world.computer("PC-1")
    other, _ = world.computer("PC-2")
    job = world.approve(world.ask(world.ticket(), mine))
    assert world.take(other) is None
    world.take(mine)
    assert code(world.remote.report, world.seen(other), job["job_id"], 0, "", False) == "not_found"
    assert world.status(job) == "running"


def test_an_approval_lapses():
    world = World()
    computer, _ = world.computer()
    job = world.approve(world.ask(world.ticket(), computer))
    world.now += timedelta(minutes=31)
    assert world.take(computer) is None and world.status(job) == "expired"


def test_a_request_lapses():
    world = World()
    computer, _ = world.computer()
    job = world.ask(world.ticket(), computer)
    world.now += timedelta(hours=25)
    assert code(world.approve, job) == "expired"


def test_closing_the_ticket_stops_what_was_not_taken():
    world = World()
    computer, _ = world.computer()
    ticket = world.ticket()
    job = world.approve(world.ask(ticket, computer))
    world.work.change_ticket(ticket, {"status": "cancelled"})
    assert world.take(computer) is None and world.status(job) == "cancelled"


def test_changed_commands_are_neither_approved_nor_handed_out(monkeypatch, tmp_path):
    folder = tmp_path / "runbooks"
    shutil.copytree(catalogue.FOLDER, folder)
    monkeypatch.setattr(catalogue, "FOLDER", folder)
    world = World()
    computer, _ = world.computer()
    ticket = world.ticket()
    approved = world.approve(world.ask(ticket, computer, "win_flush_dns"))
    waiting = world.ask(ticket, computer, "win_restart_spooler")
    for name in ("win_flush_dns", "win_restart_spooler"):
        (folder / f"{name}.ps1").write_bytes(b"shutdown /s\n")
    assert code(world.approve, waiting) == "runbook_changed"
    assert world.take(computer) is None and world.status(approved) == "cancelled"
    assert world.remote.repo.get_job(waiting["job_id"])["script"] != "shutdown /s\n"


def test_cancelling():
    world = World()
    computer, _ = world.computer()
    ticket = world.ticket()
    job = world.ask(ticket, computer)
    assert code(world.approve, job, "joe", "it_staff", False, "cancel") == "forbidden"
    assert world.approve(job, "sam", "it_staff", what="cancel")["status"] == "cancelled"
    job = world.approve(world.ask(ticket, computer))
    assert world.approve(job, "boss", "owner", what="cancel")["status"] == "cancelled"
    job = world.approve(world.ask(ticket, computer))
    world.take(computer)
    assert code(world.approve, job, what="cancel") == "already_decided"      # already running


def test_silence_becomes_unknown_and_a_late_report_is_kept():
    world = World()
    computer, _ = world.computer()
    job = world.approve(world.ask(world.ticket(), computer))
    world.take(computer)
    world.now += timedelta(minutes=11)
    assert world.remote.jobs("boss", "owner", False)[0]["status"] == "unknown"
    assert world.take(computer) is None                        # never handed out again
    assert world.remote.report(world.seen(computer), job["job_id"], 0, "late", False)["status"] == "done"


@pytest.mark.parametrize("exit_code, refused, status", [(1, False, "failed"), (0, True, "failed"),
                                                       (3221225786, False, "failed")])
def test_failures(exit_code, refused, status):
    world = World()
    computer, _ = world.computer()
    job = world.approve(world.ask(world.ticket(), computer))
    world.take(computer)
    done = world.remote.report(world.seen(computer), job["job_id"], exit_code, "x" * 20000, refused)
    assert done["status"] == status and len(done["output"]) == 8000
    assert -2**31 <= done["exit_code"] < 2**31


@pytest.mark.parametrize("job_id, exit_code", [("1", 0), (None, 0), (1, "0"), (1, None), (1, True),
                                               (1, 2**40)])
def test_bad_reports(job_id, exit_code):
    world = World()
    computer, _ = world.computer()
    assert code(world.remote.report, computer, job_id, exit_code, "", False) == "bad_request"


def test_what_the_pages_get():
    world = World()
    computer, _ = world.computer()
    one, two = world.ticket("one"), world.ticket("two")
    old = world.approve(world.ask(one, computer, "win_flush_dns"), what="reject")
    new = world.ask(two, computer, "win_check_basics")
    rows = world.remote.jobs("boss", "owner", False)
    assert [r["job_id"] for r in rows] == [new["job_id"], old["job_id"]]
    assert rows[0]["blocked"] == "" and rows[0]["mine"] is False
    assert world.remote.jobs("sam", "it_staff", False)[0]["blocked"] == "not_an_approver"
    assert [r["job_id"] for r in world.remote.jobs("boss", "owner", False, one)] == [old["job_id"]]


def test_without_the_tables(monkeypatch):
    monkeypatch.setattr(remote_repo.MemoryRepo, "ready", lambda self: False)
    world = World()
    assert code(world.remote.computers) == "db_update_needed"
    assert code(world.remote.agent, "x" * 43) == "db_update_needed"


@pytest.mark.parametrize("kind", ["job_requested", "job_self", "job_failed"])
@pytest.mark.parametrize("language", ["th", "en"])
def test_notices_read_well(kind, language):
    subject, detail = notices.render(kind, {"ticket": 7, "computer": "PC-1", "by": "sam",
                                            "runbook": "win_flush_dns"}, language)
    assert "TKT-0007" in subject and "PC-1" in detail
    assert "{" not in subject + detail and "win_flush_dns" not in detail


# ── routes ──────────────────────────────────────────────────────────────────

class Site:
    def __init__(self, lan_url=URL):
        self.accounts = AccountService(AccountRepo())
        boss = self.accounts.create_first_owner("boss", "Boss", "owner-test-pass-71")
        for name, role in (("sam", "it_staff"), ("mint", "dept_member")):
            self.accounts.create_user(boss, username=name, name=name.title(), role=role, dept="it",
                                      password="staff-test-pass-54")
            self.accounts.repo.update_user(name, must_change=False)
        self.store = _LabStore()
        self.app = create_app(store=self.store, floor_data={"rooms": [], "devices": [], "links": []},
                              accounts=self.accounts, monitoring=True, public_base_url=ORIGIN,
                              allowed_origins=frozenset({ORIGIN}), lan_url=lan_url)
        self.remote = self.app.state.remote
        self.number = self.app.state.work.report("mint", "Mint", {"title": "printer"})["ticket_id"]
        self.door = lan_app.create_lan_app(
            repo=self.accounts.repo, work=self.app.state.work, base_url=URL, remote=self.remote,
            audit=self.app.state.audit)

    def signed(self, name):
        client = TestClient(self.app, base_url=ORIGIN, client=("127.0.0.1", 50000),
                            headers={"origin": ORIGIN})
        password = "owner-test-pass-71" if name == "boss" else "staff-test-pass-54"
        assert client.post("/api/v1/auth/login",
                           json={"username": name, "password": password}).status_code == 200
        return client

    def pc(self, address="192.168.1.60", **headers):
        return TestClient(self.door, base_url=URL, client=(address, 51000), headers=headers)


def error(reply) -> str:
    return reply.json()["error"]["code"]


def test_the_whole_way():
    site = Site()
    boss, sam, agent = site.signed("boss"), site.signed("sam"), site.pc()
    made = boss.post("/api/v1/computers", json={"name": "PC-ACC"})
    assert made.status_code == 201 and made.json()["data"]["server"] == URL
    secret = made.json()["data"]["code"]
    enrolled = agent.post("/agent/enroll", json={"code": secret, "hostname": "ACC02"})
    assert enrolled.status_code == 201, enrolled.text
    key = {"authorization": "Bearer " + enrolled.json()["data"]["token"]}
    assert agent.post("/agent/next", json={}, headers=key).json()["data"]["job"] is None
    listed = sam.get("/api/v1/computers").json()["data"]
    assert listed["computers"][0]["online"] and listed["manage"] is False
    assert {r["id"] for r in listed["runbooks"]} == set(catalogue.RUNBOOKS)
    asked = sam.post(f"/api/v1/tickets/{site.number}/jobs",
                     json={"computer_id": 1, "runbook": "win_flush_dns", "reason": "ชื่อไม่เจอ"})
    assert asked.status_code == 201, asked.text
    job = asked.json()["data"]["job"]
    assert error(sam.post(f"/api/v1/jobs/{job['job_id']}/decision",
                          json={"decision": "approve"})) == "not_an_approver"
    ok = boss.post(f"/api/v1/jobs/{job['job_id']}/decision", json={"decision": "approve"})
    assert ok.status_code == 200, ok.text
    taken = agent.post("/agent/next", json={}, headers=key).json()["data"]["job"]
    assert set(taken) == {"id", "runbook", "sha256"}                  # never a command
    done = agent.post("/agent/result", headers=key,
                      json={"job_id": taken["id"], "exit_code": 0, "output": "สำเร็จ\nline",
                            "refused": False})
    assert done.status_code == 200, done.text
    shown = boss.get(f"/api/v1/jobs?ticket={site.number}").json()["data"]["jobs"][0]
    assert shown["status"] == "done" and shown["output"] == "สำเร็จ\nline"
    rows = site.store.list_audit(50)
    actions = {r.action for r in rows}
    assert {"computer_add", "computer_enroll", "job_request", "job_decide", "job_taken",
            "job_result"} <= actions
    written = json.dumps([r.detail for r in rows], ensure_ascii=False)
    for text in (secret, key["authorization"][7:], "ชื่อไม่เจอ", "สำเร็จ", "ipconfig"):
        assert text not in written
    assert job["sha256"] in written


def test_who_may_use_the_it_routes():
    site = Site()
    mint, sam = site.signed("mint"), site.signed("sam")
    for reply in (mint.get("/api/v1/computers"), mint.get("/api/v1/jobs"),
                  mint.post(f"/api/v1/tickets/{site.number}/jobs", json={}),
                  mint.post("/api/v1/jobs/1/decision", json={})):
        assert reply.status_code == 403
    for reply in (sam.post("/api/v1/computers", json={"name": "x"}),
                  sam.post("/api/v1/computers/1/code", json={}),
                  sam.post("/api/v1/computers/1/revoke", json={})):
        assert reply.status_code == 403
    boss = site.signed("boss")
    for headers in ({"origin": "https://evil.example"}, {"x-forwarded-for": "1.2.3.4"}):
        assert boss.post("/api/v1/computers", json={"name": "x"}, headers=headers).status_code == 403
    assert site.remote.computers() == []


def test_computers_need_the_door():
    boss = Site(lan_url="").signed("boss")
    assert boss.get("/api/v1/computers").json()["data"]["server"] == ""
    assert error(boss.post("/api/v1/computers", json={"name": "x"})) == "lan_off"


def test_the_main_server_has_no_agent_routes():
    site = Site()
    anyone = TestClient(site.app, base_url=ORIGIN, client=("127.0.0.1", 1))
    assert anyone.post("/agent/next", json={}).status_code in (401, 403, 404)


@pytest.mark.parametrize("headers", [{"origin": URL}, {"origin": "https://evil.example"},
                                     {"cookie": "__Host-fm_staff=x"},
                                     {"x-forwarded-for": "1.2.3.4"}, {"host": "evil.example"}])
def test_web_pages_and_proxies_cannot_call_the_agent_routes(headers):
    site = Site()
    assert site.pc().post("/agent/next", json={}, headers=headers).status_code == 403


def test_the_door_refuses_what_an_agent_never_does():
    site = Site()
    assert site.pc("8.8.8.8").post("/agent/next", json={}).status_code == 403
    assert site.pc().get("/agent/next").status_code == 405
    assert site.pc().put("/agent/result", json={}).status_code == 405
    assert site.pc().post("/agent/next", content=b"{}",
                          headers={"content-type": "text/plain"}).status_code == 400
    for headers in ({}, {"authorization": "Bearer " + "x" * 43}, {"authorization": "Basic abc"}):
        reply = site.pc().post("/agent/next", json={}, headers=headers)
        assert reply.status_code == 401
    assert site.pc().post("/agent/result", json={"output": "x" * 50000}).status_code == 401
    assert site.pc().post("/agent/result", json={"output": "x" * 70000}).status_code == 413
    assert site.pc().post("/agent/next", json={"x": "x" * 20000}).status_code == 413
    assert site.pc().post("/agent/shell", json={}).status_code == 404


def test_guessing_codes_is_slowed():
    site = Site()
    agent = site.pc()
    replies = [agent.post("/agent/enroll", json={"code": "x" * 24}).status_code
               for _ in range(lan_app.PER_ADDRESS + 2)]
    assert replies.count(403) == lan_app.PER_ADDRESS and replies[-1] == 429


def test_no_agent_routes_without_the_service():
    site = Site()
    door = lan_app.create_lan_app(repo=site.accounts.repo, work=site.app.state.work, base_url=URL)
    client = TestClient(door, base_url=URL, client=("192.168.1.60", 1))
    assert client.post("/agent/next", json={}).status_code == 404


# ── the folder IT copies ────────────────────────────────────────────────────

def test_the_agent_kit_holds_what_the_installer_needs(monkeypatch, tmp_path):
    monkeypatch.setattr(launch, "REPO", tmp_path)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    lan = launch.prepare_lan(launch.parse(["--lan", "127.0.0.1", "--lan-port", str(port)]))
    kit = lan["agent_kit"]
    assert {p.name for p in kit.iterdir()} == {
        "install.ps1", "uninstall.ps1", "vissanix-agent.ps1", "runbooks", "vissanix-ca.crt"}
    for runbook in catalogue.listed():
        copied = (kit / "runbooks" / f"{runbook['id']}.ps1").read_bytes()
        assert hashlib.sha256(copied).hexdigest() == runbook["sha256"]
    assert b"PRIVATE KEY" not in b"".join(p.read_bytes() for p in kit.rglob("*") if p.is_file())
    assert str(kit) in "\n".join(launch.lan_notes(lan))


# ── the real agent, run by Windows PowerShell ───────────────────────────────

POWERSHELL = shutil.which("powershell.exe")
needs_powershell = pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell is not here")


class Served:
    """The staff door over plain HTTP on 127.0.0.1, which the agent allows for this machine."""

    def __init__(self, tmp_path):
        self.site = Site()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        door = lan_app.create_lan_app(repo=self.site.accounts.repo, work=self.site.app.state.work,
                                      base_url=url, remote=self.site.remote)
        self.server = uvicorn.Server(uvicorn.Config(door, host="127.0.0.1", port=port,
                                                    log_level="warning", lifespan="off"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                break
            time.sleep(0.05)
        self.folder = tmp_path / "VISSANIX Agent"             # a space, like Program Files
        shutil.copytree(catalogue.AGENT_FOLDER, self.folder)
        shutil.copytree(catalogue.FOLDER, self.folder / "runbooks")
        _, secret = self.site.remote.add_computer("boss", "PC-TEST")
        token, _ = self.site.remote.enroll(secret, "test")
        (self.folder / "agent.json").write_text(json.dumps({"server": url, "token": token}),
                                                encoding="ascii")

    def approved(self, runbook):
        job = self.site.remote.request("sam", self.site.number, 1, runbook, "")
        return self.site.remote.decide("boss", "owner", False, job["job_id"], "approve", "")

    def run(self, *switches):
        env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
        return subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
             "-File", str(self.folder / "vissanix-agent.ps1"), "-Once", *switches],
            capture_output=True, timeout=90, env=env, stdin=subprocess.DEVNULL)

    def job(self, job):
        return self.site.remote.repo.get_job(job["job_id"])

    def close(self):
        self.server.should_exit = True
        self.thread.join(timeout=10)


@pytest.fixture
def served(tmp_path):
    made = Served(tmp_path)
    yield made
    made.close()


@needs_powershell
def test_the_agent_asks_and_does_nothing_without_work(served):
    done = served.run()
    assert done.returncode == 0, done.stderr
    assert served.site.remote.computers()[0]["online"]
    assert "started" in (served.folder / "agent.log").read_text(errors="replace")


@needs_powershell
def test_the_agent_dry_run(served):
    job = served.approved("win_restart_computer")
    done = served.run("-DryRun")
    assert done.returncode == 0, done.stderr
    row = served.job(job)
    assert row["status"] == "done", row["output"]
    assert "was not run" in row["output"]


@needs_powershell
def test_the_agent_really_runs_the_read_only_check(served):
    job = served.approved("win_check_basics")
    served.run()
    row = served.job(job)
    assert row["status"] == "done" and row["exit_code"] == 0, row["output"]
    assert "Print service" in row["output"] and "Disk " in row["output"]


@needs_powershell
def test_exit_codes_and_errors_come_back(served, monkeypatch, tmp_path):
    folder = tmp_path / "stand-ins"
    shutil.copytree(catalogue.FOLDER, folder)
    script = b'"first line"\nWrite-Error "went wrong"\nexit 3\n'
    (folder / "win_flush_dns.ps1").write_bytes(script)
    (served.folder / "runbooks" / "win_flush_dns.ps1").write_bytes(script)
    monkeypatch.setattr(catalogue, "FOLDER", folder)
    job = served.approved("win_flush_dns")
    served.run()
    row = served.job(job)
    assert row["status"] == "failed" and row["exit_code"] == 3, row["output"]
    assert "first line" in row["output"] and "went wrong" in row["output"]
    assert not list(served.folder.glob("run-*"))                    # nothing left behind


@needs_powershell
@pytest.mark.parametrize("damage, said", [("change", "differs from the one approved"),
                                          ("remove", "does not have the runbook")])
def test_a_file_that_is_not_the_approved_one_is_not_run(served, tmp_path, damage, said):
    target = served.folder / "runbooks" / "win_flush_dns.ps1"
    marker = tmp_path / "ran.txt"
    if damage == "change":
        target.write_bytes(f'"x" | Set-Content "{marker}"\n'.encode("ascii", "replace"))
    else:
        target.unlink()
    job = served.approved("win_flush_dns")
    served.run()
    row = served.job(job)
    assert row["status"] == "failed" and said in row["output"], row["output"]
    assert not marker.exists()


@needs_powershell
def test_the_agent_insists_on_https_elsewhere(served):
    (served.folder / "agent.json").write_text(
        json.dumps({"server": "http://192.168.1.10:8443", "token": "x" * 43}), encoding="ascii")
    done = served.run()
    assert done.returncode != 0 and b"https" in done.stderr + done.stdout


# ── PostgreSQL ──────────────────────────────────────────────────────────────

def _secret(name):
    path = ROOT / "deploy" / "db" / "secrets" / name
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def _reachable():
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", 5432)) == 0


@pytest.fixture(scope="module")
def databases():
    """App role DSNs: every migration, and without the one for computers."""
    from floormon.store.migration_runner import for_database
    from tests.floormon import pgsuper
    superuser, app_role = (pgsuper.password() if pgsuper.usable() else ""), _secret("fm_control_password")
    if not (_reachable() and superuser and app_role):
        pytest.skip("no PostgreSQL where the superuser password works (set FM_TEST_PG_SUPERUSER_FILE)")
    import psycopg
    from psycopg.conninfo import make_conninfo

    def dsn(user, password, name):
        return make_conninfo(host="127.0.0.1", port=5432, user=user, password=password, dbname=name)

    names = [f"fm_test_{uuid.uuid4().hex[:12]}" for _ in range(2)]
    files = sorted((ROOT / "floormon" / "store" / "migrations").glob("*.sql"))
    try:
        for name, wanted in zip(names, (files, [f for f in files if "remote" not in f.name])):
            with psycopg.connect(dsn("postgres", superuser, "postgres"), autocommit=True) as admin:
                admin.execute(f"CREATE DATABASE {name} TEMPLATE template0 ENCODING 'UTF8'")
            with psycopg.connect(dsn("postgres", superuser, name), autocommit=True) as conn:
                for file in wanted:
                    conn.execute(for_database(file.read_text(encoding="utf-8"), name))
        yield tuple(dsn("fm_control", app_role, name) for name in names)
    finally:
        with psycopg.connect(dsn("postgres", superuser, "postgres"), autocommit=True) as admin:
            for name in names:
                admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def test_postgres_the_whole_way(databases):
    from floormon.store.pg_store import PgStore
    store = PgStore.from_dsn(databases[0])
    try:
        world = World(PgRepo(store.pool), remote_repo.PgRepo(store.pool))
        computer, token = world.computer()
        assert code(world.remote.add_computer, "boss", "pc-1") == "name_taken"
        ticket = world.ticket()
        job = world.ask(ticket, computer, "win_clear_print_queue")
        assert code(world.ask, ticket, computer, "win_clear_print_queue") == "already_requested"
        world.approve(job)
        assert world.take(computer)["id"] == job["job_id"] and world.take(computer) is None
        done = world.remote.report(world.seen(computer), job["job_id"], 0, "ok", False)
        assert done["status"] == "done" and done["script"] == job["script"]
        rows = world.remote.jobs("boss", "owner", False, ticket)
        assert rows[0]["computer"] == "PC-1" and rows[0]["title"] == "printer"
        assert len(world.remote.jobs("boss", "owner", False)) == 1
        world.remote.revoke(computer["computer_id"])
        assert code(world.remote.agent, token) == "unauthorized"
        world.computer()                                              # the name is free again
        import psycopg
        for table in ("fm_job", "fm_computer"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with store.pool.connection() as conn:
                    conn.execute(f"DELETE FROM {table}")
    finally:
        store.close()


def test_postgres_without_the_tables(databases):
    from floormon.store.pg_store import PgStore
    store = PgStore.from_dsn(databases[1])
    try:
        world = World(PgRepo(store.pool), remote_repo.PgRepo(store.pool))
        assert world.remote.ready() is False
        assert code(world.remote.computers) == "db_update_needed"
        assert world.work.tickets(False) == []
    finally:
        store.close()
