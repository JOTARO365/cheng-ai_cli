"""
tests/floormon/test_work.py
---------------------------
Tickets and work orders: the rules, the routes, and PostgreSQL on a throwaway
database (skipped when cheng_pg is not running).  Never touches `cheng`.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_work.py -q
"""
from __future__ import annotations

import asyncio
import json
import socket
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo as AccountRepo
from floormon.accounts.service import AccountService
from floormon.server import auth
from floormon.server.app import create_app
from floormon.server.run import _LabStore
from floormon.work import notices, rules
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

    def __init__(self, repo=None, approvers=("boss",)):
        self.approvers = set(approvers)
        self.now = NOW
        self.status = {"sw-core": "DOWN", "ap-1": "OK", "pc-1": "OK"}
        self.incident_id = str(uuid.uuid4())
        self.service = WorkService(
            repo or MemoryRepo(), devices=self.devices, links=lambda: FLOOR["links"],
            incident=self.incident, clock=lambda: self.now,
            people=lambda: [{"username": "sam", "name": "Sam"}],
            approvers=lambda: self.approvers)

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

    def risky(self, order):
        return next(i for i, s in enumerate(order["body"]["steps"]) if s["risk"])

    def approve(self, order, index=None):
        """sam asks, boss approves."""
        index = self.risky(order) if index is None else index
        row = self.service.request_approval("sam", order["wo_id"], index, "stuck")
        return self.service.decide("boss", "owner", False, row["approval_id"], "approve", "")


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
    risky = world.risky(order)
    for extra in ({}, {"confirm": True}):               # saying so is no longer enough
        with pytest.raises(rules.WorkError) as caught:
            world.change(order, step={"index": risky, "done": True}, **extra)
        assert code(caught) == "approval_needed"
    world.approve(order)
    order = world.change(order, step={"index": risky, "done": True})
    assert order["body"]["steps"][risky]["approved_by"] == "boss"
    assert order["approvals"][risky]["state"] == "used"
    order = world.change(order, step={"index": risky, "done": False})
    assert order["body"]["steps"][risky]["by"] == ""
    assert "approved_by" not in order["body"]["steps"][risky]
    with pytest.raises(rules.WorkError) as caught:      # one approval, one time
        world.change(order, step={"index": risky, "done": True})
    assert code(caught) == "approval_needed"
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
        if step["risk"]:
            world.approve(order, index)
        order = world.change(order, step={"index": index, "done": True})
    world.status["sw-core"] = "OK"
    order = world.change(order, status="done")
    assert order["status"] == "done" and order["body"]["closed_despite"] == []


def test_without_the_approval_table_the_person_confirms(monkeypatch):
    monkeypatch.setattr(MemoryRepo, "ready_more", lambda self: False)
    world = World()
    order = world.order()
    risky = world.risky(order)
    assert order["approvals_on"] is False
    with pytest.raises(rules.WorkError) as caught:
        world.change(order, step={"index": risky, "done": True})
    assert code(caught) == "approval_needed"
    assert world.change(order, step={"index": risky, "done": True}, confirm=True)
    with pytest.raises(rules.WorkError) as caught:
        world.service.approvals("boss", "owner", True)
    assert code(caught) == "db_update_needed"
    assert world.service.sla_due() == []


# ── approvals ───────────────────────────────────────────────────────────────

def _asked(world, who="sam"):
    order = world.order()
    return order, world.service.request_approval(who, order["wo_id"], world.risky(order), "why")


def decide(world, row, who="boss", role="owner", fresh=False, what="approve"):
    return world.service.decide(who, role, fresh, row["approval_id"], what, "")


def test_a_request_says_what_it_is_about():
    world = World()
    order, row = _asked(world)
    assert row["state"] == "pending" and row["step_key"] == "restart"
    assert row["device_id"] == "sw-core" and row["impact"] == "ap-1, pc-1"
    assert row["expires_at"] == NOW + timedelta(hours=24)
    listed = world.service.approvals("boss", "owner", False)
    assert listed[0]["blocked"] == "" and listed[0]["mine"] is False
    assert listed[0]["title"] == "printer"
    with pytest.raises(rules.WorkError) as caught:
        world.service.request_approval("sam", order["wo_id"], world.risky(order), "")
    assert code(caught) == "already_requested"


@pytest.mark.parametrize("index", [0, 99, None, True])
def test_only_steps_that_interrupt_service_are_asked_for(index):
    world = World()
    order = world.order()
    with pytest.raises(rules.WorkError) as caught:
        world.service.request_approval("sam", order["wo_id"], index, "")
    assert code(caught) == "bad_request"


@pytest.mark.parametrize("who, role", [("sam", "it_staff"), ("joe", "it_staff"),
                                       ("mint", "dept_member")])
def test_staff_cannot_approve(who, role):
    world = World()
    _, row = _asked(world)
    with pytest.raises(rules.WorkError) as caught:
        decide(world, row, who, role, True)
    assert code(caught) == "not_an_approver"


def test_ones_own_request_needs_another_approver_if_there_is_one():
    world = World(approvers=("boss", "ada"))
    _, row = _asked(world, "boss")
    with pytest.raises(rules.WorkError) as caught:
        decide(world, row, "boss", "owner", True)
    assert code(caught) == "self_not_allowed"
    after = decide(world, row, "ada", "it_admin")
    assert after["state"] == "approved" and after["self_approved"] is False


def test_the_only_approver_may_approve_their_own_after_signing_in_again():
    world = World(approvers=("boss",))
    _, row = _asked(world, "boss")
    assert world.service.approvals("boss", "owner", False)[0]["blocked"] == "sign_in_again"
    with pytest.raises(rules.WorkError) as caught:
        decide(world, row, "boss", "owner", False)
    assert code(caught) == "sign_in_again"
    after = decide(world, row, "boss", "owner", True)
    assert after["self_approved"] is True and after["expires_at"] == NOW + timedelta(hours=4)


def test_rejected_requests_can_be_asked_again():
    world = World()
    order, row = _asked(world)
    assert decide(world, row, what="reject")["state"] == "rejected"
    with pytest.raises(rules.WorkError) as caught:
        decide(world, row)
    assert code(caught) == "already_decided"
    with pytest.raises(rules.WorkError) as caught:
        world.change(order, step={"index": row["step_index"], "done": True})
    assert code(caught) == "approval_needed"
    assert world.service.request_approval("sam", order["wo_id"], row["step_index"], "")


def test_requests_and_approvals_lapse():
    world = World()
    order, row = _asked(world)
    world.now += timedelta(hours=25)
    assert world.service.approvals("boss", "owner", True)[0]["state"] == "expired"
    with pytest.raises(rules.WorkError) as caught:
        decide(world, row)
    assert code(caught) == "expired"
    again = world.service.request_approval("sam", order["wo_id"], row["step_index"], "")
    decide(world, again)
    world.now += timedelta(hours=5)
    with pytest.raises(rules.WorkError) as caught:
        world.change(world.service.order(order["wo_id"]),
                     step={"index": row["step_index"], "done": True})
    assert code(caught) == "approval_needed"
    assert world.service.request_approval("sam", order["wo_id"], row["step_index"], "")


def test_the_asker_can_withdraw_and_nobody_else_can_cancel():
    world = World()
    _, row = _asked(world)
    with pytest.raises(rules.WorkError) as caught:
        decide(world, row, what="cancel")
    assert code(caught) == "forbidden"
    assert decide(world, row, "sam", "it_staff", what="cancel")["state"] == "cancelled"


def test_an_approval_is_for_that_step_on_that_device_only():
    world = World()
    order, row = _asked(world)
    decide(world, row)
    other = world.order(device_id="ap-1", title="other")
    with pytest.raises(rules.WorkError) as caught:
        world.change(other, step={"index": world.risky(other), "done": True})
    assert code(caught) == "approval_needed"
    changed = world.service.repo.get_order(order["wo_id"])
    changed["body"]["device_id"] = "ap-1"
    world.service.repo.update_order(order["wo_id"], changed["version"], {"body": changed["body"]})
    with pytest.raises(rules.WorkError) as caught:
        world.change(world.service.order(order["wo_id"]),
                     step={"index": row["step_index"], "done": True})
    assert code(caught) == "approval_needed"


@pytest.mark.parametrize("ending", ["done", "cancel"])
def test_an_ended_order_takes_its_requests_with_it(ending):
    world = World()
    order, _ = _asked(world)
    if ending == "done":
        order = world.change(order, report="r")
        world.change(order, status="done", confirm=True)
    else:
        world.service.change_ticket(order["ticket_id"], {"status": "cancelled"})
    assert world.service.approvals("boss", "owner", True)[0]["state"] == "cancelled"


# ── SLA warnings ────────────────────────────────────────────────────────────

def test_each_warning_is_sent_once():
    world = World()
    ticket = world.ticket(priority="P2")
    assert world.service.sla_due() == []
    world.now += timedelta(hours=3, minutes=30)
    [(kind, params)] = world.service.sla_due()
    assert kind == "sla_due_soon" and params["ticket"] == ticket["ticket_id"]
    assert world.service.sla_due() == []
    world.now += timedelta(hours=1)
    assert [k for k, _ in world.service.sla_due()] == ["sla_overdue"]
    assert world.service.sla_due() == []
    world.service.change_ticket(ticket["ticket_id"], {"priority": "P4"})
    world.now += timedelta(hours=30)
    assert [k for k, _ in world.service.sla_due()] == ["sla_overdue"]


def test_reopening_warns_again_and_finished_tickets_do_not():
    world = World()
    ticket = world.ticket(priority="P1")
    world.now += timedelta(hours=2)
    assert len(world.service.sla_due()) == 1
    world.service.change_ticket(ticket["ticket_id"], {"status": "done"})
    assert world.service.sla_due() == []
    world.service.change_ticket(ticket["ticket_id"], {"status": "open"})
    assert len(world.service.sla_due()) == 1


class Bot:
    def __init__(self):
        self.said = []

    async def post_notice(self, text):
        self.said.append(text)


class Mailer:
    def __init__(self, configured=True):
        self.configured, self.queued = configured, []

    def status(self):
        return {"configured": self.configured}

    def notice(self, kind, params):
        if self.configured:
            self.queued.append(kind)
        return self.configured


def test_nothing_is_marked_while_nobody_can_be_told():
    world = World()
    world.ticket(priority="P1")
    world.now += timedelta(hours=2)
    silent = SimpleNamespace(mailer=Mailer(False))
    assert asyncio.run(notices.check_once(world.service, silent)) == 0
    bot, mail = Bot(), Mailer()
    state = SimpleNamespace(mailer=mail, irc_bot=bot)
    assert asyncio.run(notices.check_once(world.service, state)) == 1
    assert mail.queued == ["sla_overdue"] and "TKT-0001" in bot.said[0]


@pytest.mark.parametrize("kind, params", [
    ("sla_due_soon", {"ticket": 3, "title": "t", "priority": "P1", "assignee": "",
                      "due": NOW.isoformat()}),
    ("sla_overdue", {"ticket": 3, "title": "t", "priority": "P1", "assignee": "sam", "due": "bad"}),
    ("approval_requested", {"wo": 2, "device": "sw", "step": "restart", "by": "sam"}),
    ("approval_self", {"wo": 2, "device": "", "step": "restart", "by": "boss"}),
    ("ticket_reported", {"ticket": 3, "title": "t\nPRIVMSG #x :y", "priority": "P3", "by": "mint"})])
def test_notices_read_well_in_both_languages(kind, params):
    for language in ("th", "en"):
        subject, body = notices.render(kind, params, language)
        assert subject and body and "{" not in subject + body and "\n" not in subject + body


@pytest.mark.parametrize("kind", ["unknown", "steps", "nobody"])
def test_an_unknown_notice_is_harmless(kind):
    assert notices.render(kind, {})[1] == ""


def test_a_notice_becomes_an_email():
    from floormon.notify import mail
    config = mail.MailConfig("127.0.0.1", 25, "none", "a@example.com", ("b@example.com",))
    item = {"kind": "work_notice", "notice": "ticket_reported", "ts": NOW.isoformat(),
            "params": {"ticket": 4, "title": "จอดับ", "priority": "P2", "by": "mint"}}
    message = mail.compose(config, [item])
    assert "TKT-0004" in message["Subject"] and "จอดับ" in message.get_content()
    incident = {"kind": "incident_opened", "root": "sw", "affected": ["sw"], "ts": NOW.isoformat()}
    both = mail.compose(config, [item, incident])
    assert "2" in both["Subject"] and "sw" in both.get_content() and "จอดับ" in both.get_content()


def test_the_bot_cannot_be_made_to_send_commands():
    from floormon.irc.bot import IRCBot
    bot = IRCBot(password="x")
    sent = []

    async def privmsg(target, text):
        sent.append((target, text))

    bot._privmsg = privmsg
    asyncio.run(bot.post_notice("hello\r\nQUIT :bye\x00"))
    assert len(sent) == 1 and sent[0][0] == "#it-ops"
    assert not any(c in sent[0][1] for c in "\r\n\x00")


# ── staff reporting their own problems ──────────────────────────────────────

def test_a_report_shows_only_what_the_reporter_needs():
    world = World()
    seen = world.service.report("mint", "Mint", {
        "title": "จอดับ", "place": "ฝ่ายขาย", "detail": "เปิดไม่ติด", "urgent": True,
        "priority": "P1", "assignee": "mint"})
    assert seen["priority"] == "P2" and seen["taken"] is False
    assert not {"device_id", "detail", "assignee", "incident_id", "due_at"} & set(seen)
    full = world.service.tickets(False)[0]
    assert full["reporter"] == "Mint" and full["created_by"] == "mint"
    assert full["detail"] == "ฝ่ายขาย\nเปิดไม่ติด" and full["assignee"] == ""
    assert world.service.my_tickets("joe") == []


def test_reports_are_limited_per_hour_and_while_open():
    world = World()
    for number in range(rules.MEMBER_PER_HOUR):
        world.service.report("mint", "Mint", {"title": f"t{number}"})
    with pytest.raises(rules.WorkError) as caught:
        world.service.report("mint", "Mint", {"title": "one more"})
    assert code(caught) == "too_many"
    world.service.report("joe", "Joe", {"title": "someone else"})
    world.now += timedelta(hours=2)
    for number in range(rules.MEMBER_OPEN_MAX - rules.MEMBER_PER_HOUR):
        world.service.report("mint", "Mint", {"title": f"u{number}"})
    world.now += timedelta(hours=2)
    with pytest.raises(rules.WorkError) as caught:      # the most that may be open
        world.service.report("mint", "Mint", {"title": "too many open"})
    assert code(caught) == "too_many"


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


def test_a_member_reports_and_sees_only_their_own():
    signed, store, _ = _app()
    member, staff = signed("mint"), signed("sam")
    assert member.get("/api/v1/my/tickets").json()["data"] == {"ready": True, "tickets": []}
    made = member.post("/api/v1/my/tickets", json={"title": "จอดับ", "detail": "ความลับ"})
    assert made.status_code == 201 and "device_id" not in made.json()["data"]["ticket"]
    staff.post("/api/v1/tickets", json={"title": "ของไอที"})
    mine = member.get("/api/v1/my/tickets").json()["data"]["tickets"]
    assert [t["title"] for t in mine] == ["จอดับ"]
    all_of_them = staff.get("/api/v1/tickets").json()["data"]["tickets"]
    assert {t["title"] for t in all_of_them} == {"จอดับ", "ของไอที"}
    for path in ("/api/v1/tickets", "/api/v1/workorders", "/api/v1/approvals", "/api/v1/devices"):
        assert member.get(path).status_code == 403, path
    row = [r for r in store.list_audit(20) if r.actor == "mint" and r.action == "ticket_create"][0]
    assert row.detail["source"] == "self"
    assert "ความลับ" not in json.dumps(row.detail, ensure_ascii=False)


@pytest.mark.parametrize("headers", [{"origin": "http://evil.example"},
                                     {"x-forwarded-for": "1.2.3.4"}])
def test_reports_only_from_these_pages_here(headers):
    signed, _, _ = _app()
    member = signed("mint")
    reply = member.post("/api/v1/my/tickets", headers=headers, json={"title": "x"})
    assert reply.status_code == 403


def test_reporting_needs_a_sign_in():
    signed, _, _ = _app()
    anyone = TestClient(signed("mint").app, base_url=ORIGIN, client=("127.0.0.1", 50000),
                        headers={"origin": ORIGIN})
    assert anyone.get("/api/v1/my/tickets").status_code == 401
    assert anyone.post("/api/v1/my/tickets", json={"title": "x"}).status_code == 401


def test_asking_and_approving_through_the_pages():
    signed, store, incident_id = _app()
    staff, boss = signed("sam"), signed("boss")
    ticket = staff.post("/api/v1/tickets",
                        json={"incident_id": incident_id}).json()["data"]["ticket"]
    order = staff.post("/api/v1/workorders",
                       json={"ticket_id": ticket["ticket_id"]}).json()["data"]["workorder"]
    risky = next(i for i, s in enumerate(order["body"]["steps"]) if s["risk"])
    path = f"/api/v1/workorders/{order['wo_id']}"
    tick = {"version": order["version"], "step": {"index": risky, "done": True}, "confirm": True}
    assert staff.post(path, json=tick).json()["error"]["code"] == "approval_needed"
    asked = staff.post(path + "/approval", json={"step_index": risky, "reason": "ค้าง"})
    assert asked.status_code == 201
    number = asked.json()["data"]["approval"]["approval_id"]
    decision = f"/api/v1/approvals/{number}/decision"
    refused = staff.post(decision, json={"decision": "approve"})
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "not_an_approver"
    listed = boss.get("/api/v1/approvals").json()
    assert listed["source"] == "live" and listed["data"]["approvals"][0]["blocked"] == ""
    approved = boss.post(decision, json={"decision": "approve"}).json()["data"]["approval"]
    assert approved["state"] == "approved"
    assert staff.post(path, json=tick).status_code == 200
    actions = [r.action for r in store.list_audit(30)]
    assert "approval_request" in actions and "approval_decide" in actions


def test_a_fresh_sign_in_is_recent():
    from floormon.server.work_api import _fresh
    now = datetime.now(timezone.utc)
    assert _fresh({"since": now.isoformat()})
    assert not _fresh({"since": (now - timedelta(minutes=16)).isoformat()})
    assert not _fresh({"role": "owner"}) and not _fresh({"since": "yesterday"})
    assert _fresh({"role": "admin"})                      # development stub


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
    """App role DSNs: every migration, none of the work ones, tickets without approvals."""
    from floormon.store.migration_runner import for_database
    from tests.floormon import pgsuper
    superuser, app_role = (pgsuper.password() if pgsuper.usable() else ""), _secret("fm_control_password")
    if not (_reachable() and superuser and app_role):
        pytest.skip("no PostgreSQL where the superuser password works (set FM_TEST_PG_SUPERUSER_FILE)")
    import psycopg
    from psycopg.conninfo import make_conninfo

    def dsn(user, password, name):
        return make_conninfo(host="127.0.0.1", port=5432, user=user, password=password, dbname=name)

    names = [f"fm_test_{uuid.uuid4().hex[:12]}" for _ in range(3)]
    files = sorted((ROOT / "floormon" / "store" / "migrations").glob("*.sql"))
    try:
        older = [f for f in files if not any(part in f.name for part in
                                               ("tickets", "work_approvals", "triage", "remote"))]
        middle = [f for f in files if "work_approvals" not in f.name]
        for name, wanted in zip(names, (files, older, middle)):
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
    world.approve(order)
    order = world.change(order, step={"index": world.risky(order), "done": True})
    assert order["approvals"][world.risky(order)]["state"] == "used"
    order = world.change(order, report="บันทึกภาษาไทย")
    stale = {**order, "version": 1}
    with pytest.raises(rules.WorkError):
        world.change(stale, report="old")
    world.status["sw-core"] = "OK"
    order = world.change(order, status="done", confirm=True)
    assert order["body"]["report"] == "บันทึกภาษาไทย" and order["version"] == 5
    ticket = world.service.tickets(True)[0]
    assert ticket["status"] == "done" and ticket["closed_at"] is not None
    assert world.service.orders()[0]["steps_done"] == 2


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
    for table in ("fm_work_approval", "fm_work_order", "fm_ticket"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with store.pool.connection() as conn:
                conn.execute(f"DELETE FROM {table}")


def test_postgres_without_the_migration(pg):
    repo = PgRepo(pg(1).pool)
    assert repo.ready() is False
    with pytest.raises(rules.WorkError, match="db_update_needed"):
        World(repo).service.tickets(False)


def test_postgres_approvals_warnings_and_reports(pg):
    world = World(PgRepo(pg().pool))
    order = world.order(title="approval run", priority="P1")
    row = world.service.request_approval("sam", order["wo_id"], world.risky(order), "x")
    with pytest.raises(rules.WorkError) as caught:
        world.service.request_approval("sam", order["wo_id"], world.risky(order), "x")
    assert code(caught) == "already_requested"
    assert decide(world, row)["state"] == "approved"
    with pytest.raises(rules.WorkError) as caught:
        decide(world, row)
    assert code(caught) == "already_decided"
    world.now += timedelta(hours=2)
    due = [p["ticket"] for _, p in world.service.sla_due()]
    assert order["ticket_id"] in due and world.service.sla_due() == []
    seen = world.service.report("mint", "Mint", {"title": "จากพนักงาน"})
    assert [t["ticket_id"] for t in world.service.my_tickets("mint")] == [seen["ticket_id"]]


def test_postgres_with_tickets_but_not_approvals(pg):
    repo = PgRepo(pg(2).pool)
    assert repo.ready() is True and repo.ready_more() is False
    world = World(repo)
    order = world.order()
    risky = world.risky(order)
    ticked = world.change(order, step={"index": risky, "done": True}, confirm=True)
    assert ticked["body"]["steps"][risky]["done"] and ticked["approvals_on"] is False
    world.now += timedelta(days=2)
    assert world.service.sla_due() == []
    world.service.change_ticket(order["ticket_id"], {"priority": "P4"})   # no missing column
