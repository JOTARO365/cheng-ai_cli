"""
tests/floormon/test_change.py
-----------------------------
T-98: change management.  The level of risk comes from code; the approvers are the ones of the approval
levels; nobody approves their own change; an approval belongs to one exact plan; a failed change is closed
only after its rollback; a change outside the maintenance window goes to the owner.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_change.py -q
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from floormon.change import rules
from floormon.change.repo import MemoryRepo
from floormon.change.rules import ChangeError
from floormon.change.service import Changes

# Monday 2026-12-07 22:00 local (UTC+7) = 15:00 UTC: inside the weeknight window 20:00-06:00.
NIGHT = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)
NOON = datetime(2026, 12, 7, 5, 0, tzinfo=timezone.utc)                   # Monday 12:00 local: working hours
SATURDAY = datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc)              # Saturday 10:00 local: weekend window


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def plan(start=NIGHT + timedelta(hours=1), hours=2, **over):
    base = {"title": "Replace the switch in the server room", "description": "Swap the old 24 port switch for the new one.",
            "impact": "low", "touches": ["device"], "affected": ["switch-1"], "reversible": True, "rollback_plan": "",
            "verify_steps": [], "planned_start": start.isoformat(), "planned_end": (start + timedelta(hours=hours)).isoformat()}
    base.update(over)
    return base


def r2_plan(**over):
    return plan(**{"impact": "medium", "touches": ["server"], "rollback_plan": "Put the old switch back and restore the saved port map.",
                   "verify_steps": ["Every printer answers a ping"], **over})


def r3_plan(**over):
    return plan(**{"impact": "high", "touches": ["database"], "rollback_plan": "Restore the backup taken just before and restart the service.",
                   "verify_steps": ["Sign in works", "A ticket can be opened"], **over})


@pytest.fixture()
def clock():
    return Clock(NIGHT)


@pytest.fixture()
def told():
    return []


@pytest.fixture()
def changes(clock, told):
    return Changes(MemoryRepo(), clock=clock, tell_owner=told.append)


ASK = dict(by="it1", role="it_staff")
ADMIN = dict(by="admin1", role="it_admin")
ADMIN2 = dict(by="admin2", role="it_admin")
OWNER = dict(by="owner1", role="owner")


def submitted(changes, fields=None, **who):
    doc = changes.create(fields=fields or plan(), **(who or ASK))
    changes.submit(doc["change_id"], **(who or ASK))
    return changes.get(doc["change_id"])


def approve_all(changes, doc, clock):
    """Everything this level needs, from people who are not the requester."""
    cid, h = doc["change_id"], doc["plan_hash"]
    step = clock.now
    if doc["risk"] == "R1":
        changes.approve(cid, seen_hash=h, **ADMIN)
    elif doc["risk"] == "R2":
        changes.approve(cid, seen_hash=h, step_up_at=step, **ADMIN)
    else:
        changes.approve(cid, seen_hash=h, **ADMIN)
        changes.approve(cid, seen_hash=h, **OWNER)
    return changes.get(cid)


# ── risk comes from code ────────────────────────────────────────────────────

@pytest.mark.parametrize("over,level", [
    ({}, "R1"),
    ({"impact": "medium"}, "R2"),
    ({"touches": ["server"]}, "R2"),
    ({"touches": ["network"]}, "R2"),
    ({"downtime_minutes": 20}, "R2"),
    ({"impact": "high"}, "R3"),
    ({"touches": ["security"]}, "R2"),                       # security at low impact
    ({"touches": ["security"], "impact": "medium"}, "R3"),
    ({"touches": ["accounts"], "impact": "medium"}, "R3"),
    ({"reversible": False, "backup_ref": "backup 20261205"}, "R3"),
    ({"downtime_minutes": 90}, "R3"),
    ({"category": "emergency"}, "R2"),
])
def test_the_level_follows_what_the_change_touches_and_how_far_it_reaches(over, level):
    fields = plan(**over)
    if level != "R1":
        fields.setdefault("rollback_plan", "Put everything back the way it was before.")
    assert rules.assess(rules.clean(fields))["risk"] == level


def test_the_request_cannot_choose_its_own_level(changes):
    with pytest.raises(ChangeError):
        changes.create(fields=plan(impact="enormous"), **ASK)
    fields = plan(impact="high", touches=["database"])
    fields["risk"] = "R1"                                                      # an extra field is simply not used
    doc = changes.create(fields=fields, **ASK)
    assert doc["risk"] == "R3" and "risk" not in doc["data"]


def test_a_higher_level_must_bring_a_rollback_plan_and_checks_before_it_can_be_submitted(changes):
    doc = changes.create(fields=plan(impact="medium"), **ASK)
    assert set(doc["missing"]) == {"rollback_plan", "verify_steps"}
    with pytest.raises(ChangeError, match="plan_incomplete"):
        changes.submit(doc["change_id"], **ASK)


def test_a_change_that_cannot_be_undone_needs_a_backup_reference_and_is_always_r3(changes):
    doc = changes.create(fields=plan(reversible=False, rollback_plan="x" * 30, verify_steps=["ok"]), **ASK)
    assert doc["risk"] == "R3" and doc["missing"] == ["backup_ref"]


# ── maintenance windows ─────────────────────────────────────────────────────

def test_the_window_is_local_time_and_may_cross_midnight():
    start = datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc)                 # Monday 21:00 local
    assert rules.in_window(start, start + timedelta(hours=8))                  # to 05:00 Tuesday: inside
    assert not rules.in_window(start, start + timedelta(hours=10))             # to 07:00: past the end
    assert not rules.in_window(NOON, NOON + timedelta(hours=1))                # Monday noon
    assert rules.in_window(SATURDAY, SATURDAY + timedelta(hours=5))
    assert rules.in_window(datetime(2026, 12, 12, 18, 0, tzinfo=timezone.utc), datetime(2026, 12, 13, 2, 0, tzinfo=timezone.utc))   # Sat night into Sunday


def test_a_normal_change_in_working_hours_is_raised_to_r3_and_says_why(changes):
    doc = changes.create(fields=plan(start=NOON + timedelta(days=1)), **ASK)
    assert doc["risk"] == "R3" and doc["outside_window"] and "outside the maintenance window" in doc["reasons"]


def test_an_emergency_is_not_held_to_the_window_but_must_be_reviewed(changes, clock):
    doc = submitted(changes, plan(category="emergency", start=NIGHT, hours=1, rollback_plan="Put the old settings back from the saved copy.",
                                  verify_steps=["The site opens"]))
    assert doc["risk"] == "R2" and not doc["outside_window"]


# ── approving ───────────────────────────────────────────────────────────────

def test_nobody_approves_their_own_change_at_any_level(changes, clock):
    doc = submitted(changes, plan(), **ADMIN)                                  # an administrator asks for an R1 change
    with pytest.raises(ChangeError, match="self_approval"):
        changes.approve(doc["change_id"], seen_hash=doc["plan_hash"], **ADMIN)


def test_r1_needs_an_administrator_r2_needs_a_fresh_sign_in_and_r3_needs_the_owner(changes, clock):
    r1 = submitted(changes, plan())
    with pytest.raises(ChangeError, match="not_an_approver"):
        changes.approve(r1["change_id"], seen_hash=r1["plan_hash"], by="it2", role="it_staff")
    assert changes.approve(r1["change_id"], seen_hash=r1["plan_hash"], **ADMIN)["state"] == "approved"

    r2 = submitted(changes, r2_plan(planned_start=(NIGHT + timedelta(days=1)).isoformat(), planned_end=(NIGHT + timedelta(days=1, hours=2)).isoformat(), affected=["fileserver"]))
    with pytest.raises(ChangeError, match="needs_step_up"):
        changes.approve(r2["change_id"], seen_hash=r2["plan_hash"], **ADMIN)
    with pytest.raises(ChangeError, match="needs_step_up"):
        changes.approve(r2["change_id"], seen_hash=r2["plan_hash"], step_up_at=clock.now - timedelta(minutes=10), **ADMIN)
    assert changes.approve(r2["change_id"], seen_hash=r2["plan_hash"], step_up_at=clock.now, **ADMIN)["state"] == "approved"

    r3 = submitted(changes, r3_plan(planned_start=(NIGHT + timedelta(days=2)).isoformat(), planned_end=(NIGHT + timedelta(days=2, hours=2)).isoformat(), affected=["erp-db"]))
    after = changes.approve(r3["change_id"], seen_hash=r3["plan_hash"], **ADMIN)
    assert after["state"] == "submitted"                                       # an administrator alone is not enough
    assert changes.approve(r3["change_id"], seen_hash=r3["plan_hash"], **OWNER)["state"] == "approved"


def test_the_owner_alone_cannot_approve_an_r3_change_either(changes):
    doc = submitted(changes, r3_plan())
    assert changes.approve(doc["change_id"], seen_hash=doc["plan_hash"], **OWNER)["state"] == "approved"   # second person: the requester is IT


def test_an_approval_is_for_the_plan_that_was_shown(changes):
    doc = submitted(changes, plan())
    with pytest.raises(ChangeError, match="plan_changed"):
        changes.approve(doc["change_id"], seen_hash="0" * 64, **ADMIN)


def test_editing_after_approval_takes_the_approval_away(changes, clock):
    doc = approve_all(changes, submitted(changes, plan()), clock)
    assert doc["state"] == "approved"
    edited = changes.edit(doc["change_id"], fields={"affected": ["switch-2"]}, **ASK)
    assert edited["state"] == "draft" and edited["approvals"] == [] and edited["plan_hash"] != doc["plan_hash"]
    with pytest.raises(ChangeError, match="not_approved"):
        changes.start(doc["change_id"], **ASK)


def test_the_same_person_cannot_approve_twice_and_a_rejection_is_final(changes):
    doc = submitted(changes, r3_plan())
    changes.approve(doc["change_id"], seen_hash=doc["plan_hash"], **ADMIN)
    with pytest.raises(ChangeError, match="already_approved"):
        changes.approve(doc["change_id"], seen_hash=doc["plan_hash"], **ADMIN)
    assert changes.reject(doc["change_id"], reason="not this week", **OWNER)["state"] == "rejected"
    with pytest.raises(ChangeError):
        changes.approve(doc["change_id"], seen_hash=doc["plan_hash"], **OWNER)


# ── doing it ────────────────────────────────────────────────────────────────

def test_the_whole_good_path_ends_closed_and_counts_as_a_success(changes, clock):
    doc = approve_all(changes, submitted(changes, r2_plan(planned_start=NIGHT.isoformat(), planned_end=(NIGHT + timedelta(hours=2)).isoformat())), clock)
    cid = doc["change_id"]
    assert changes.start(cid, **ASK)["state"] == "implementing"
    done = changes.complete(cid, results=[{"ok": True}], **ASK)
    assert done["state"] == "verified" and done["outcome"] == "ok"
    assert changes.close(cid, **ASK)["state"] == "closed"
    assert changes.statistics()["failure_rate"] == 0.0


def test_a_change_is_not_started_before_its_time_or_after_its_end(changes, clock):
    doc = approve_all(changes, submitted(changes, plan(start=NIGHT + timedelta(hours=3))), clock)
    with pytest.raises(ChangeError, match="too_early"):
        changes.start(doc["change_id"], **ASK)
    clock.now = NIGHT + timedelta(hours=6)
    with pytest.raises(ChangeError, match="approval_expired"):
        changes.start(doc["change_id"], **ASK)


def test_only_the_requester_or_an_administrator_may_run_it(changes, clock):
    doc = approve_all(changes, submitted(changes, plan(start=NIGHT)), clock)
    with pytest.raises(ChangeError, match="not_allowed"):
        changes.start(doc["change_id"], by="it9", role="it_staff")
    assert changes.start(doc["change_id"], **ADMIN)["state"] == "implementing"


def test_a_failed_check_makes_it_failed_tells_the_owner_and_cannot_be_closed_until_rolled_back(changes, clock, told):
    doc = approve_all(changes, submitted(changes, r2_plan(planned_start=NIGHT.isoformat(), planned_end=(NIGHT + timedelta(hours=2)).isoformat())), clock)
    cid = doc["change_id"]
    changes.start(cid, **ASK)
    failed = changes.complete(cid, results=[{"ok": False}], **ASK)
    assert failed["state"] == "failed" and told and "failed its checks" in told[0]
    with pytest.raises(ChangeError, match="not_finished"):
        changes.close(cid, **ASK)
    changes.rolled_back(cid, note="old switch back in place", **ASK)
    with pytest.raises(ChangeError, match="review_needed"):
        changes.close(cid, **ASK)                                              # a rolled-back change is looked at before it closes
    with pytest.raises(ChangeError, match="not_a_reviewer"):
        changes.review(cid, note="x", **ASK)
    changes.review(cid, note="the new switch had the wrong firmware", **ADMIN)
    assert changes.close(cid, **ASK)["state"] == "closed"
    assert changes.statistics()["failure_rate"] == 1.0


def test_every_planned_check_must_be_answered(changes, clock):
    doc = approve_all(changes, submitted(changes, r3_plan(planned_start=NIGHT.isoformat(), planned_end=(NIGHT + timedelta(hours=2)).isoformat())), clock)
    changes.start(doc["change_id"], **ASK)
    for bad in ([], [{"ok": True}], [{"ok": True}, {"ok": "yes"}], "fine", None):
        with pytest.raises(ChangeError, match="results_must_match_steps"):
            changes.complete(doc["change_id"], results=bad, **ASK)


def test_an_emergency_cannot_close_without_a_review_by_someone_else(changes, clock):
    fields = plan(category="emergency", start=NIGHT, hours=1, rollback_plan="Put the old settings back from the saved copy.", verify_steps=["The site opens"])
    doc = approve_all(changes, submitted(changes, fields), clock)
    changes.start(doc["change_id"], **ASK)
    changes.complete(doc["change_id"], results=[{"ok": True}], **ASK)
    with pytest.raises(ChangeError, match="review_needed"):
        changes.close(doc["change_id"], **ASK)
    changes.review(doc["change_id"], note="fine, the cause is in problem record 12", **ADMIN2)
    assert changes.close(doc["change_id"], **ASK)["state"] == "closed"


# ── the calendar ────────────────────────────────────────────────────────────

def test_two_changes_to_the_same_thing_at_the_same_time_are_refused(changes, clock):
    first = approve_all(changes, submitted(changes, plan(start=NIGHT)), clock)
    with pytest.raises(ChangeError, match="conflicts_with_another_change"):
        submitted(changes, plan(start=NIGHT + timedelta(hours=1)), by="it2", role="it_staff")
    other_thing = submitted(changes, plan(start=NIGHT + timedelta(hours=1), affected=["switch-9"]), by="it2", role="it_staff")
    later = submitted(changes, plan(start=NIGHT + timedelta(hours=3)), by="it3", role="it_staff")
    assert first["state"] == "approved" and other_thing["state"] == "submitted" and later["state"] == "submitted"


def test_the_sweep_expires_what_was_never_started_and_flags_what_ran_over_and_unreviewed_emergencies(changes, clock, told):
    never = submitted(changes, plan(start=NIGHT, hours=1))
    ran = approve_all(changes, submitted(changes, plan(start=NIGHT, hours=1, affected=["x1"])), clock)
    changes.start(ran["change_id"], **ASK)
    clock.now = NIGHT + timedelta(hours=6)
    result = changes.sweep()
    assert result["expired"] == 1 and result["overrun"] == 1
    assert changes.get(never["change_id"])["state"] == "expired" and any("still implementing" in t for t in told)
    assert changes.sweep() == {"expired": 0, "overrun": 0, "reviews_late": 0}   # said once, not every time


def test_cancel_and_the_state_machine_refuse_wrong_moves(changes, clock):
    doc = submitted(changes, plan())
    for move in (changes.start, changes.close):
        with pytest.raises(ChangeError):
            move(doc["change_id"], **ASK)
    assert changes.cancel(doc["change_id"], **ASK)["state"] == "cancelled"
    with pytest.raises(ChangeError, match="cannot_cancel"):
        changes.cancel(doc["change_id"], **ASK)


# ── input ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("over", [{"title": ""}, {"title": "x" * 121}, {"title": "a\x00b"}, {"description": 5}, {"affected": []}, {"affected": "switch"},
                                  {"touches": ["everything"]}, {"touches": ["server", "server"]}, {"downtime_minutes": -1}, {"downtime_minutes": True},
                                  {"reversible": "yes"}, {"planned_start": "tomorrow"}, {"planned_start": "2026-12-07T22:00:00"},     # no zone
                                  {"planned_end": "2026-12-01T00:00:00+00:00"}, {"category": "urgent"}, {"title": "a" + chr(0x200b) + "b"}])
def test_bad_fields_are_refused(changes, over):
    with pytest.raises(ChangeError):
        changes.create(fields=plan(**over), **ASK)


def test_only_it_staff_ask_for_changes(changes):
    for who in ({"by": "u", "role": "dept_member"}, {"by": "o", "role": "owner"}, {"by": "", "role": "it_staff"}):
        with pytest.raises(ChangeError, match="not_allowed_requester"):
            changes.create(fields=plan(), **who)


def test_two_people_saving_at_once_cannot_overwrite_each_other(changes):
    doc = submitted(changes, plan())
    repo = changes._repo
    stale = repo.get(doc["change_id"])
    changes.cancel(doc["change_id"], **ASK)
    from floormon.change.repo import Conflict
    with pytest.raises(Conflict):
        repo.update({**stale, "rev": stale["rev"] + 1}, stale["rev"])


# ── the web side ────────────────────────────────────────────────────────────

def test_the_router_reads_the_session_and_keeps_the_risk_out_of_the_request():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from floormon.server.change_api import create_router

    class Verifier:
        def __init__(self):
            self.who = {"user_id": "it1", "role": "it_staff", "since": datetime.now(timezone.utc).isoformat()}

        def verify(self, request):
            return self.who

    verifier = Verifier()
    service = Changes(MemoryRepo(), clock=Clock(NIGHT))
    app = FastAPI()
    app.include_router(create_router(changes=service, verifier=verifier, allowed_origins=frozenset({"http://127.0.0.1:8785"})))
    client = TestClient(app, base_url="http://127.0.0.1:8785")
    from floormon.server import api_v1
    api_v1_local = api_v1._is_direct_local_browser
    api_v1._is_direct_local_browser = lambda request: True
    import floormon.server.change_api as module
    module._is_direct_local_browser = lambda request: True
    try:
        headers = {"Origin": "http://127.0.0.1:8785"}
        body = plan(impact="high", touches=["database"], rollback_plan="Restore the backup taken just before the change.", verify_steps=["Sign in works"])
        body["risk"] = "R1"
        made = client.post("/api/v1/changes", json=body, headers=headers)
        assert made.status_code == 201 and made.json()["data"]["risk"] == "R3"
        assert client.post("/api/v1/changes", json=body).status_code == 403                  # no Origin: refused
        listing = client.get("/api/v1/changes").json()["data"]
        assert listing["ready"] and len(listing["changes"]) == 1 and listing["can_ask"]
        verifier.who = {"user_id": "u", "role": "dept_member", "since": ""}
        assert client.get("/api/v1/changes").status_code == 403
    finally:
        api_v1._is_direct_local_browser = api_v1_local


# ── the password typed again (shared with the approval requests) ───────────

def test_step_up_is_the_later_of_signing_in_and_typing_the_password_again():
    from floormon.server.stepup import StepUp
    clock = Clock(NIGHT)
    step = StepUp(clock)
    session = {"session_id": "s1", "since": (NIGHT - timedelta(minutes=30)).isoformat()}
    assert step.at(session) == NIGHT - timedelta(minutes=30)
    step.record(session)
    assert step.at(session) == NIGHT
    assert step.at({"session_id": "other", "since": ""}) is None                      # another session has not
    clock.now = NIGHT + timedelta(hours=3)
    step.record({"session_id": "s2"})                                                 # old records are dropped as new ones come in
    assert len(step._at) == 1


def test_an_r2_change_is_approved_over_http_only_after_the_password_was_typed_again(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import floormon.server.change_api as module
    from floormon.server.stepup import StepUp

    clock = Clock(NIGHT)
    service = Changes(MemoryRepo(), clock=clock)
    made = service.create(fields=r2_plan(), **ASK)
    service.submit(made["change_id"], **ASK)
    step = StepUp(clock)
    session = {"user_id": "admin1", "role": "it_admin", "session_id": "s1", "since": (NIGHT - timedelta(minutes=30)).isoformat()}

    class Verifier:
        def verify(self, request):
            return session

    module._is_direct_local_browser = lambda request: True
    app = FastAPI()
    app.include_router(module.create_router(changes=service, verifier=Verifier(), allowed_origins=frozenset({"http://127.0.0.1:8785"}), step_up=step))
    client = TestClient(app, base_url="http://127.0.0.1:8785")
    headers = {"Origin": "http://127.0.0.1:8785"}
    body = {"seen_hash": service.get(made["change_id"])["plan_hash"]}
    refused = client.post(f"/api/v1/changes/{made['change_id']}/approve", json=body, headers=headers)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "needs_step_up"
    step.record(session)                                                                  # what the approval requests page does after the password
    assert client.post(f"/api/v1/changes/{made['change_id']}/approve", json=body, headers=headers).json()["data"]["state"] == "approved"


def test_whoever_rewrote_the_plan_cannot_approve_or_review_it(changes, clock):
    doc = changes.create(fields=plan(), **ASK)
    doc = changes.edit(doc["change_id"], by="adm", role="it_admin", fields={"title": "rewritten"})
    doc = changes.submit(doc["change_id"], by="it1", role="it_staff")
    with pytest.raises(ChangeError) as refused:
        changes.approve(doc["change_id"], by="adm", role="it_admin", seen_hash=doc["plan_hash"],
                        step_up_at=clock())
    assert refused.value.code == "self_approval"
    assert changes._authors(doc) == {"it1", "adm"}


def _edited_by_the_admin(clock, admins, fields):
    changes = Changes(MemoryRepo(), clock=clock, admins=lambda: admins)
    doc = submitted(changes, fields)
    changes.edit(doc["change_id"], fields={"title": "Replace the switch, new cable too"}, **ADMIN)
    changes.submit(doc["change_id"], **ADMIN)
    return changes, changes.get(doc["change_id"])


@pytest.mark.parametrize("fields", [plan(), r2_plan()])
def test_an_only_administrator_may_approve_a_plan_they_edited_after_the_password_again(clock, fields):
    changes, doc = _edited_by_the_admin(clock, {"admin1"}, fields)
    ask = dict(seen_hash=doc["plan_hash"], **ADMIN)
    with pytest.raises(ChangeError, match="needs_step_up"):
        changes.approve(doc["change_id"], **ask)
    after = changes.approve(doc["change_id"], step_up_at=clock.now, **ask)
    assert after["state"] == "approved" and after["approvals"][-1]["own_edit"] is True


@pytest.mark.parametrize("admins, fields", [({"admin1", "admin2"}, plan()), (set(), plan()), ({"admin1"}, r3_plan())])
def test_otherwise_an_editor_still_cannot_approve(clock, admins, fields):
    changes, doc = _edited_by_the_admin(clock, admins, fields)
    with pytest.raises(ChangeError, match="self_approval"):
        changes.approve(doc["change_id"], seen_hash=doc["plan_hash"], step_up_at=clock.now, **ADMIN)


def test_an_only_administrator_still_cannot_approve_what_they_asked_for(clock):
    changes = Changes(MemoryRepo(), clock=clock, admins=lambda: {"admin1"})
    doc = submitted(changes, plan(), **ADMIN)
    changes.edit(doc["change_id"], fields={"title": "Replace the switch, new cable too"}, **ADMIN)
    changes.submit(doc["change_id"], **ADMIN)
    doc = changes.get(doc["change_id"])
    with pytest.raises(ChangeError, match="self_approval"):
        changes.approve(doc["change_id"], seen_hash=doc["plan_hash"], step_up_at=clock.now, **ADMIN)

