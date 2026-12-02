"""
tests/floormon/test_approval_api.py
-----------------------------------
The page's API for requests that need an approval: who sees what, the hash the click is tied to,
step-up for R2, no self-approval for R3.  Only this router; no database.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_approval_api.py -q
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from floormon.accounts.service import AccountError
from floormon.approvals.repo import MemoryRepo
from floormon.approvals.service import Approvals
from floormon.server.approval_api import create_router

ORIGIN = "http://127.0.0.1:8765"


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


class Who:
    """Whoever the test says is signed in (header X-Who: name:role[:since-minutes-ago])."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock

    def verify(self, request):
        raw = request.headers.get("x-who")
        if not raw:
            return None
        parts = raw.split(":")
        ago = int(parts[2]) if len(parts) > 2 else 60
        return {"user_id": parts[0], "role": parts[1], "session_id": "s-" + parts[0],
                "since": (self.clock.now - timedelta(minutes=ago)).isoformat()}


class Accounts:
    def confirm_password(self, username, password):
        if password != "right":
            raise AccountError("invalid_login", 401)


def build():
    clock = Clock()
    approvals = Approvals(MemoryRepo(), clock=clock)
    app = FastAPI()
    app.include_router(create_router(approvals=approvals, accounts=Accounts(), verifier=Who(clock),
                                     allowed_origins=frozenset({ORIGIN}), clock=clock))
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000)), clock, approvals


def head(who: str) -> dict:
    return {"x-who": who, "origin": ORIGIN}


def ask(client, who, action, args, target=""):
    return client.post("/api/v1/approval-requests", headers=head(who),
                       json={"action": action, "args": args, "target": target})


def listing(client, who):
    reply = client.get("/api/v1/approval-requests", headers=head(who))
    assert reply.status_code == 200
    return reply.json()["data"]["requests"]


def test_needs_a_sign_in_and_a_role():
    client, _, _ = build()
    assert client.get("/api/v1/approval-requests").status_code == 403
    assert client.get("/api/v1/approval-requests", headers=head("kim:dept_member")).status_code == 403
    assert client.get("/api/v1/approval-requests", headers=head("sam:it_admin")).status_code == 200


def test_writes_need_an_allowed_origin():
    client, _, _ = build()
    reply = client.post("/api/v1/approval-requests", headers={"x-who": "ann:it_staff", "origin": "http://evil.example"},
                        json={"action": "accounts.unlock", "args": {"account": "mint"}})
    assert reply.status_code == 403


def test_ask_then_it_shows_with_a_hash_and_no_ai_note():
    client, _, _ = build()
    made = ask(client, "ann:it_staff", "accounts.create", {"account": "new.user", "role": "dept_member", "dept": "accounting"})
    assert made.status_code == 201 and made.json()["data"]["risk"] == "R3"
    [card] = listing(client, "sam:it_admin")
    assert card["status"] == "open" and card["asked_by"] == "ann" and card["risk"] == "R3"
    assert len(card["args_hash"]) == 64 and "ai_note" not in card
    assert {line["label"] for line in card["lines"]} == {"account", "role", "dept"}
    assert card["blocked"] == "" and card["mine"] is False and 0 < card["seconds_left"] <= 900


def test_only_it_staff_ask_and_unknown_actions_fail_closed():
    client, _, _ = build()
    assert ask(client, "owner1:owner", "accounts.unlock", {"account": "mint"}).status_code == 403
    assert ask(client, "ann:it_staff", "disk.wipe", {"device": "pc-1"}).status_code == 403
    assert ask(client, "ann:it_staff", "accounts.unlock", {"account": "mint", "extra": "x"}).status_code == 400


def test_r3_cannot_be_approved_by_its_asker_and_a_second_person_can():
    client, _, _ = build()
    ask(client, "sam:it_admin", "accounts.change_role", {"account": "nok", "role": "it_staff"})
    [card] = listing(client, "sam:it_admin")
    assert card["mine"] is True and card["blocked"] == "self_approval"
    refused = client.post(f"/api/v1/approval-requests/{card['approval_id']}/approve", headers=head("sam:it_admin"),
                          json={"seen_hash": card["args_hash"]})
    assert refused.status_code == 403
    ok = client.post(f"/api/v1/approval-requests/{card['approval_id']}/approve", headers=head("lee:it_admin"),
                     json={"seen_hash": card["args_hash"]})
    assert ok.status_code == 200 and ok.json()["data"]["enough"] is True
    [again] = listing(client, "lee:it_admin")
    assert again["blocked"] == "already_approved"


def test_the_click_is_tied_to_the_hash_that_was_shown():
    client, _, _ = build()
    ask(client, "ann:it_staff", "accounts.suspend", {"account": "old"})
    [card] = listing(client, "sam:it_admin")
    bad = client.post(f"/api/v1/approval-requests/{card['approval_id']}/approve", headers=head("sam:it_admin"),
                      json={"seen_hash": "0" * 64})
    assert bad.status_code == 409 and bad.json()["error"]["code"] == "hash_mismatch"


def test_it_staff_cannot_approve_and_the_owner_can_approve_r3():
    client, _, _ = build()
    ask(client, "ann:it_staff", "accounts.suspend", {"account": "old"})
    [card] = listing(client, "ann:it_staff")
    assert card["blocked"] == "not_an_approver"
    assert client.post(f"/api/v1/approval-requests/{card['approval_id']}/approve", headers=head("ann:it_staff"),
                       json={"seen_hash": card["args_hash"]}).status_code == 403
    [for_owner] = listing(client, "boss:owner")
    assert for_owner["blocked"] == ""


def test_r2_needs_the_password_again_then_it_works():
    client, clock, _ = build()
    ask(client, "ann:it_staff", "accounts.unlock", {"account": "mint"})
    [card] = listing(client, "sam:it_admin:60")                         # signed in an hour ago
    assert card["needs_step_up"] is True
    path = f"/api/v1/approval-requests/{card['approval_id']}/approve"
    first = client.post(path, headers=head("sam:it_admin:60"), json={"seen_hash": card["args_hash"]})
    assert first.status_code == 403 and first.json()["error"]["code"] == "needs_step_up"
    wrong = client.post("/api/v1/approval-requests/step-up", headers=head("sam:it_admin:60"), json={"password": "nope"})
    assert wrong.status_code == 401
    assert client.post("/api/v1/approval-requests/step-up", headers=head("sam:it_admin:60"),
                       json={"password": "right"}).status_code == 200
    [fresh] = listing(client, "sam:it_admin:60")
    assert fresh["needs_step_up"] is False
    assert client.post(path, headers=head("sam:it_admin:60"), json={"seen_hash": card["args_hash"]}).status_code == 200
    clock.now += timedelta(minutes=6)                                    # the step-up has gone stale
    [later] = listing(client, "kim:it_admin:60")
    assert later["status"] == "open" and later["needs_step_up"] is True


def test_a_recent_sign_in_counts_as_the_step_up():
    client, _, _ = build()
    ask(client, "ann:it_staff", "accounts.unlock", {"account": "mint"})
    [card] = listing(client, "sam:it_admin:2")
    assert card["needs_step_up"] is False
    assert client.post(f"/api/v1/approval-requests/{card['approval_id']}/approve", headers=head("sam:it_admin:2"),
                       json={"seen_hash": card["args_hash"]}).status_code == 200


def test_reject_closes_it_and_history_keeps_it():
    client, clock, _ = build()
    ask(client, "ann:it_staff", "accounts.suspend", {"account": "old"})
    [card] = listing(client, "sam:it_admin")
    assert client.post(f"/api/v1/approval-requests/{card['approval_id']}/reject", headers=head("sam:it_admin")).status_code == 200
    [after] = listing(client, "sam:it_admin")
    assert after["status"] == "rejected" and after["rejected_by"] == "sam" and after["blocked"] == "rejected"
    assert client.post(f"/api/v1/approval-requests/{card['approval_id']}/approve", headers=head("lee:it_admin"),
                       json={"seen_hash": card["args_hash"]}).status_code == 409
    ask(client, "ann:it_staff", "accounts.suspend", {"account": "older"})
    clock.now += timedelta(minutes=16)
    states = {c["status"] for c in listing(client, "sam:it_admin")}
    assert states == {"rejected", "expired"}


def test_the_asker_may_withdraw_theirs():
    client, _, _ = build()
    ask(client, "ann:it_staff", "accounts.suspend", {"account": "old"})
    [card] = listing(client, "ann:it_staff")
    assert client.post(f"/api/v1/approval-requests/{card['approval_id']}/reject", headers=head("ann:it_staff")).status_code == 200


def test_not_ready_without_the_tables():
    class Late(MemoryRepo):
        def ready(self):
            return False
    clock = Clock()
    app = FastAPI()
    app.include_router(create_router(approvals=Approvals(Late(), clock=clock), accounts=Accounts(), verifier=Who(clock),
                                     allowed_origins=frozenset({ORIGIN}), clock=clock))
    client = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))
    data = client.get("/api/v1/approval-requests", headers=head("sam:it_admin")).json()["data"]
    assert data == {"ready": False, "requests": []}
