"""
tests/floormon/test_problem.py
------------------------------
T-99: problem management.  A problem comes from a repeated pattern (counts and links read from the system);
a known error needs both a cause and a workaround; a cause is confirmed only by someone who did not write
it; a fix is a change that finished well; a problem is closed only after a quiet period, and is opened
again if the pattern comes back.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_problem.py -q
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from floormon.change.repo import Conflict
from floormon.insight import facts
from floormon.problem.repo import MemoryRepo
from floormon.problem.service import QUIET_DAYS, REVIEW_DAYS, ProblemError, Problems

START = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
IT = dict(by="it1", role="it_staff")
ADMIN = dict(by="admin1", role="it_admin")
ADMIN2 = dict(by="admin2", role="it_admin")
CAUSE = "The switch port on the first floor drops when the uplink cable is bent."
WORK = "Plug the printer into port 12 of the second switch until the cable is replaced."


class Clock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now


class World:
    """What the rest of the system says right now: the repeated patterns, and which changes finished well."""

    def __init__(self):
        self.signals = [{"kind": "device_incidents", "subject": "printer-2f", "count": 4, "previous": 1, "days": 7, "level": "medium",
                         "incidents": ["aaaaaaaa-1111", "bbbbbbbb-2222"], "tickets": [11, 12]}]
        self.changes = {"c-ok": {"state": "closed", "outcome": "ok"}, "c-failed": {"state": "failed", "outcome": "failed"},
                        "c-open": {"state": "approved", "outcome": ""}}


@pytest.fixture()
def clock():
    return Clock()


@pytest.fixture()
def world():
    return World()


@pytest.fixture()
def told():
    return []


@pytest.fixture()
def problems(clock, world, told):
    return Problems(MemoryRepo(), clock=clock, tell_owner=told.append, signals=lambda: world.signals, change_of=lambda cid: world.changes.get(cid))


def investigating(problems, **kw):
    doc = problems.from_signal(key="device_incidents|printer-2f", **IT)
    problems.investigate(doc["problem_id"], **IT)
    return problems.get(doc["problem_id"])


def known(problems):
    doc = investigating(problems)
    problems.note_cause(doc["problem_id"], root_cause=CAUSE, workaround=WORK, **IT)
    problems.known_error(doc["problem_id"], **IT)
    return problems.get(doc["problem_id"])


def confirmed(problems):
    doc = known(problems)
    problems.confirm_cause(doc["problem_id"], evidence="Swapped the cable in the lab: the drops stopped, and came back with the old one.", **ADMIN)
    return problems.get(doc["problem_id"])


# ── from a repeated pattern ─────────────────────────────────────────────────

def test_a_pattern_becomes_a_problem_with_the_counts_and_links_read_from_the_system(problems):
    cands = problems.candidates()
    assert [c["key"] for c in cands] == ["device_incidents|printer-2f"] and cands[0]["count"] == 4
    doc = problems.from_signal(key="device_incidents|printer-2f", **IT)
    assert doc["state"] == "open" and doc["subject"] == "printer-2f" and "4 device incidents" in doc["title"]
    assert doc["incidents"] == ["aaaaaaaa-1111", "bbbbbbbb-2222"] and doc["tickets"] == [11, 12]
    assert problems.candidates() == []                                          # covered now


def test_a_pattern_that_is_not_there_cannot_be_made_a_problem_and_nor_twice(problems):
    with pytest.raises(ProblemError, match="no_such_pattern"):
        problems.from_signal(key="device_incidents|nothing", **IT)
    with pytest.raises(ProblemError, match="no_such_pattern"):
        problems.from_signal(key=["x"], **IT)
    problems.from_signal(key="device_incidents|printer-2f", **IT)
    with pytest.raises(ProblemError, match="already_a_problem"):
        problems.from_signal(key="device_incidents|printer-2f", **ADMIN)


def test_the_signal_shapes_the_insight_really_produces_all_work(problems, world):
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    rows = [{"ticket_id": i, "status": "done", "created_at": now - timedelta(days=2), "closed_at": now - timedelta(days=1),
             "due_at": now - timedelta(days=1, hours=5), "device_id": "", "title": "Cannot print", "created_by": "u1", "priority": "normal"} for i in range(1, 5)]
    found = facts.signals(rows, [], {"u1": "accounting"}, now)
    assert found and all("kind" in f and "subject" in f and "count" in f for f in found)
    world.signals = found
    for c in problems.candidates():
        made = problems.from_signal(key=c["key"], **IT)
        assert made["title"] and made["description"]                              # a signal with no subject or no earlier count still reads well
        problems._repo._docs.clear()


# ── the road to a known error ───────────────────────────────────────────────

def test_a_known_error_needs_both_a_cause_and_a_workaround(problems):
    doc = investigating(problems)
    with pytest.raises(ProblemError, match="cause_and_workaround_needed"):
        problems.known_error(doc["problem_id"], **IT)
    problems.note_cause(doc["problem_id"], root_cause=CAUSE, **IT)
    with pytest.raises(ProblemError, match="cause_and_workaround_needed"):
        problems.known_error(doc["problem_id"], **IT)
    problems.note_cause(doc["problem_id"], root_cause=CAUSE, workaround="short", **IT)
    with pytest.raises(ProblemError, match="cause_and_workaround_needed"):
        problems.known_error(doc["problem_id"], **IT)
    problems.note_cause(doc["problem_id"], root_cause=CAUSE, workaround=WORK, **IT)
    assert problems.known_error(doc["problem_id"], **IT)["state"] == "known_error"


def test_a_known_error_is_told_to_staff_with_its_workaround_and_whether_the_cause_is_confirmed(problems):
    doc = known(problems)
    shown = problems.known_errors("printer")
    assert shown == [{"problem_id": doc["problem_id"], "title": doc["title"], "subject": "printer-2f", "workaround": WORK,
                      "root_cause": CAUSE, "confirmed": False, "review_by": (START + timedelta(days=REVIEW_DAYS)).date().isoformat()}]
    assert problems.known_errors("scanner") == [] and len(problems.known_errors()) == 1


def test_a_problem_that_is_not_a_known_error_is_not_listed_as_one(problems):
    investigating(problems)
    assert problems.known_errors() == []


# ── confirming the cause ────────────────────────────────────────────────────

def test_the_author_cannot_confirm_the_cause_and_only_administrators_can(problems):
    doc = known(problems)
    with pytest.raises(ProblemError, match="not_allowed"):
        problems.confirm_cause(doc["problem_id"], evidence="I checked", **IT)
    wrote = problems.get(doc["problem_id"])["events"]
    assert next(e["by"] for e in reversed(wrote) if e["event"] == "cause_noted") == "it1"
    problems.note_cause(doc["problem_id"], root_cause=CAUSE, workaround=WORK, by="admin1", role="it_admin")
    with pytest.raises(ProblemError, match="author_cannot_confirm"):
        problems.confirm_cause(doc["problem_id"], evidence="I checked", **ADMIN)
    assert problems.confirm_cause(doc["problem_id"], evidence="I checked it twice", **ADMIN2)["cause"]["by"] == "admin2"


def test_changing_the_cause_takes_the_confirmation_away_but_changing_the_workaround_does_not(problems):
    doc = confirmed(problems)
    problems.note_cause(doc["problem_id"], root_cause=CAUSE, workaround=WORK + " Or use port 13.", **IT)
    assert problems.get(doc["problem_id"])["cause"] is not None
    problems.note_cause(doc["problem_id"], root_cause=CAUSE + " Also the patch panel.", **IT)
    assert problems.get(doc["problem_id"])["cause"] is None


# ── the fix ─────────────────────────────────────────────────────────────────

def test_resolving_needs_a_confirmed_cause(problems):
    doc = known(problems)
    with pytest.raises(ProblemError, match="cause_not_confirmed"):
        problems.resolve(doc["problem_id"], fix_note="Replaced the cable on the first floor.", **IT)


@pytest.mark.parametrize("change,code", [("c-failed", "change_not_finished_well"), ("c-open", "change_not_finished_well"), ("c-none", "no_such_change")])
def test_a_fix_by_change_must_be_a_change_that_finished_well(problems, change, code):
    doc = confirmed(problems)
    with pytest.raises(ProblemError, match=code):
        problems.resolve(doc["problem_id"], fix_change=change, **IT)


def test_a_fix_by_a_finished_change_or_by_a_note_resolves(problems):
    doc = confirmed(problems)
    assert problems.resolve(doc["problem_id"], fix_change="c-ok", **IT)["state"] == "resolved"
    other = Problems(MemoryRepo(), clock=Clock(), signals=lambda: [], change_of=lambda c: None)
    made = other.create(fields={"title": "Slow login", "description": "Logins take a minute every morning."}, **IT)
    other.investigate(made["problem_id"], **IT)
    other.note_cause(made["problem_id"], root_cause=CAUSE, workaround=WORK, **IT)
    other.confirm_cause(made["problem_id"], evidence="Measured it before and after", **ADMIN)
    with pytest.raises(ProblemError, match="bad_fix_note"):
        other.resolve(made["problem_id"], fix_note="done", **IT)
    assert other.resolve(made["problem_id"], fix_note="Moved the profile share to the faster disk; no change was needed.", **IT)["state"] == "resolved"


# ── closing, and the pattern coming back ────────────────────────────────────

def test_a_resolved_problem_closes_only_after_a_quiet_period_and_only_by_an_administrator(problems, clock, world):
    doc = confirmed(problems)
    problems.resolve(doc["problem_id"], fix_change="c-ok", **IT)
    world.signals = []
    with pytest.raises(ProblemError, match="not_allowed"):
        problems.close(doc["problem_id"], **IT)
    with pytest.raises(ProblemError, match="too_soon"):
        problems.close(doc["problem_id"], **ADMIN)
    clock.now += timedelta(days=QUIET_DAYS)
    assert problems.close(doc["problem_id"], **ADMIN)["state"] == "closed"


def test_if_the_pattern_comes_back_the_problem_is_opened_again_and_the_old_confirmation_is_gone(problems, clock, world):
    doc = confirmed(problems)
    problems.resolve(doc["problem_id"], fix_change="c-ok", **IT)
    clock.now += timedelta(days=QUIET_DAYS + 1)                                  # quiet period passed...
    world.signals = [dict(world.signals[0], incidents=[*world.signals[0]["incidents"], "dddddddd-9999"])]      # ...but a new incident was counted
    with pytest.raises(ProblemError, match="recurred"):
        problems.close(doc["problem_id"], **ADMIN)
    again = problems.get(doc["problem_id"])
    assert again["state"] == "investigating" and again["cause"] is None and again["fix"] is None and again["reopened"] == 1
    assert problems.statistics()["reopened"] == 1


def test_the_sweep_closes_quiet_problems_reopens_returning_ones_and_flags_old_known_errors_once(problems, clock, world, told):
    quiet = confirmed(problems)
    problems.resolve(quiet["problem_id"], fix_change="c-ok", **IT)
    world.signals = [dict(world.signals[0], subject="scanner-1", incidents=["cccccccc-3333"], tickets=[])]
    back = problems.from_signal(key="device_incidents|scanner-1", **IT)
    problems.investigate(back["problem_id"], **IT)
    problems.note_cause(back["problem_id"], root_cause=CAUSE, workaround=WORK, **IT)
    problems.confirm_cause(back["problem_id"], evidence="Measured before and after", **ADMIN)
    problems.resolve(back["problem_id"], fix_note="Replaced the power supply of the scanner.", **IT)
    old = Problems(problems._repo, clock=clock, tell_owner=told.append, signals=lambda: world.signals, change_of=lambda c: world.changes.get(c))
    world.signals = [dict(world.signals[0], subject="scanner-1", incidents=["cccccccc-3333", "eeeeeeee-4444"])]     # the first pattern is gone, the second has a new incident
    clock.now += timedelta(days=QUIET_DAYS + 1)
    result = old.sweep()
    assert result["closed"] == 1 and result["reopened"] == 1
    assert old.get(quiet["problem_id"])["state"] == "closed" and old.get(back["problem_id"])["state"] == "investigating"
    ke = Problems(MemoryRepo(), clock=clock, tell_owner=told.append, signals=lambda: [], change_of=lambda c: None)
    made = ke.create(fields={"title": "Odd printer", "description": "It drops jobs at noon.", "subject": "printer-9"}, **IT)
    ke.investigate(made["problem_id"], **IT)
    ke.note_cause(made["problem_id"], root_cause=CAUSE, workaround=WORK, **IT)
    ke.known_error(made["problem_id"], **IT)
    clock.now += timedelta(days=REVIEW_DAYS + 1)
    assert ke.sweep()["reviews_due"] == 1 and ke.sweep()["reviews_due"] == 0 and any("due for review" in t for t in told)


# ── who may do what, and bad input ──────────────────────────────────────────

def test_only_it_writes_and_only_administrators_decide(problems):
    for who in ({"by": "u", "role": "dept_member"}, {"by": "o", "role": "owner"}):
        with pytest.raises(ProblemError, match="not_allowed"):
            problems.create(fields={"title": "x", "description": "y"}, **who)
        with pytest.raises(ProblemError, match="not_allowed"):
            problems.from_signal(key="device_incidents|printer-2f", **who)
    doc = investigating(problems)
    with pytest.raises(ProblemError, match="not_allowed"):
        problems.reject(doc["problem_id"], reason="duplicate", **IT)
    assert problems.reject(doc["problem_id"], reason="duplicate of problem 3", **ADMIN)["state"] == "rejected"
    with pytest.raises(ProblemError, match="cannot_reject"):
        problems.reject(doc["problem_id"], reason="again", **ADMIN)


@pytest.mark.parametrize("fields", [{"title": ""}, {"title": "x" * 141, "description": "d"}, {"title": "ok", "description": 5}, {"title": "ok"},
                                    {"title": "a\x00b", "description": "d"}, {"title": "ok", "description": "d", "subject": "s" * 81}])
def test_bad_fields_are_refused(problems, fields):
    with pytest.raises(ProblemError):
        problems.create(fields=fields, **IT)
    with pytest.raises(ProblemError):
        problems.create(fields="nope", **IT)


def test_links_are_checked_and_deduplicated(problems):
    doc = problems.create(fields={"title": "Printer", "description": "Keeps failing"}, **IT)
    pid = doc["problem_id"]
    problems.link(pid, incidents=["abcdef12-3456", "abcdef12-3456"], tickets=[5, 5, 6], **IT)
    assert problems.get(pid)["incidents"] == ["abcdef12-3456"] and problems.get(pid)["tickets"] == [5, 6]
    for bad in ({"incidents": ["'; drop table"]}, {"tickets": [0]}, {"tickets": [True]}, {"tickets": ["5"]}, {"incidents": "x"}):
        with pytest.raises(ProblemError, match="bad_links"):
            problems.link(pid, **bad, **IT)


def test_the_order_of_steps_is_kept(problems):
    doc = problems.from_signal(key="device_incidents|printer-2f", **IT)
    for move in (lambda: problems.known_error(doc["problem_id"], **IT), lambda: problems.note_cause(doc["problem_id"], root_cause=CAUSE, **IT),
                 lambda: problems.resolve(doc["problem_id"], fix_note="Replaced the cable on the first floor.", **IT),
                 lambda: problems.close(doc["problem_id"], **ADMIN)):
        with pytest.raises(ProblemError):
            move()
    problems.investigate(doc["problem_id"], **IT)
    with pytest.raises(ProblemError, match="not_open"):
        problems.investigate(doc["problem_id"], **IT)


def test_the_board_orders_by_how_much_it_is_linked_to_and_two_savers_cannot_overwrite_each_other(problems):
    big = problems.from_signal(key="device_incidents|printer-2f", **IT)
    small = problems.create(fields={"title": "Tiny", "description": "One ticket"}, **IT)
    assert [r["problem_id"] for r in problems.board()] == [big["problem_id"], small["problem_id"]]
    stale = problems._repo.get(small["problem_id"])
    problems.investigate(small["problem_id"], **IT)
    with pytest.raises(Conflict):
        problems._repo.update({**stale, "rev": stale["rev"] + 1}, stale["rev"])


def test_the_router_reads_the_session_and_takes_counts_from_the_system_not_the_request():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import floormon.server.problem_api as module

    class Verifier:
        who = {"user_id": "it1", "role": "it_staff"}

        def verify(self, request):
            return self.who

    clock, world = Clock(), World()
    service = Problems(MemoryRepo(), clock=clock, signals=lambda: world.signals, change_of=lambda c: world.changes.get(c))
    app = FastAPI()
    app.include_router(module.create_router(problems=service, verifier=Verifier(), allowed_origins=frozenset({"http://127.0.0.1:8785"})))
    client = TestClient(app, base_url="http://127.0.0.1:8785")
    module._is_direct_local_browser = lambda request: True
    headers = {"Origin": "http://127.0.0.1:8785"}
    assert client.get("/api/v1/problems/candidates").json()["data"]["candidates"][0]["count"] == 4
    made = client.post("/api/v1/problems/from-signal", json={"key": "device_incidents|printer-2f", "count": 999, "incidents": ["zzzzzzzz"]}, headers=headers)
    assert made.status_code == 201 and made.json()["data"]["incidents"] == ["aaaaaaaa-1111", "bbbbbbbb-2222"]
    assert client.post("/api/v1/problems/from-signal", json={"key": "device_incidents|printer-2f"}).status_code == 403      # no Origin
    pid = made.json()["data"]["problem_id"]
    assert client.post(f"/api/v1/problems/{pid}/investigate", json={}, headers=headers).json()["data"]["state"] == "investigating"
    assert client.post(f"/api/v1/problems/{pid}/reject", json={"reason": "x"}, headers=headers).status_code == 403            # staff cannot reject
    listing = client.get("/api/v1/problems").json()["data"]
    assert listing["ready"] and listing["can_write"] and len(listing["problems"]) == 1
    Verifier.who = {"user_id": "u", "role": "dept_member"}
    assert client.get("/api/v1/problems").status_code == 403


def test_a_pattern_still_inside_its_window_made_of_the_same_old_records_has_not_come_back(problems, clock, world):
    doc = confirmed(problems)
    problems.resolve(doc["problem_id"], fix_change="c-ok", **IT)                 # the signal still lists the same incidents and tickets
    clock.now += timedelta(days=QUIET_DAYS + 1)
    assert problems.sweep()["reopened"] == 0 and problems.get(doc["problem_id"])["state"] == "closed"
    # and one more run of the same old records, a day after the fix, does not reopen it either
    again = Problems(MemoryRepo(), clock=clock, signals=lambda: world.signals, change_of=lambda cid: world.changes.get(cid))
    made = again.from_signal(key="device_incidents|printer-2f", **IT)
    again.investigate(made["problem_id"], **IT)
    again.note_cause(made["problem_id"], root_cause=CAUSE, workaround=WORK, **IT)
    again.confirm_cause(made["problem_id"], evidence="Measured before and after", **ADMIN)
    again.resolve(made["problem_id"], fix_note="Replaced the uplink cable on the first floor.", **IT)
    clock.now += timedelta(days=1)
    assert again.sweep()["reopened"] == 0 and again.get(made["problem_id"])["state"] == "resolved"
