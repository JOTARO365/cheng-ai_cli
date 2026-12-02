"""
tests/floormon/test_approvals.py
--------------------------------
Approvals tied to a hash of what was asked for (T-61): one character of difference is refused, an
approval is used once and expires, who must approve depends on the risk the table gives, and the
doer checks it all again.  In memory; the PostgreSQL side is checked against the migration file.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_approvals.py -q
"""
from __future__ import annotations

import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from floormon.approvals import registry
from floormon.approvals.repo import FIELDS, MemoryRepo
from floormon.approvals.service import (STEP_UP_SEC, STALE_SEC, ApprovalError, Approvals, bootstrap_allowed, canonical,
                                        enough, hash_of)

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[2]


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class Site:
    def __init__(self, **kwargs):
        self.clock = Clock()
        self.repo = MemoryRepo()
        self.events = []
        self.told = []
        self.approvals = Approvals(self.repo, clock=self.clock, audit=lambda event, **f: self.events.append((event, f)),
                                   tell_owner=self.told.append, **kwargs)

    def ask(self, action="accounts.create", args=None, by="mint", kind="human", role="it_staff"):
        args = args if args is not None else {"account": "new.user", "role": "dept_member", "dept": "accounting"}
        return self.approvals.request(requester_sub=by, requester_kind=kind, requester_role=role,
                                      action_type=action, args=args)

    def approve(self, made, sub, role, **kwargs):
        kwargs.setdefault("seen_hash", made["args_hash"])
        return self.approvals.approve(made["approval_id"], approver_sub=sub, approver_role=role, **kwargs)


def refused(call, code):
    with pytest.raises(ApprovalError) as err:
        call()
    assert err.value.code == code, err.value.code


R3_ARGS = {"account": "new.user", "role": "dept_member", "dept": "accounting"}
R2_ARGS = {"account": "mint"}
R1_ARGS = {"device": "sw-core"}


# ── the table ───────────────────────────────────────────────────────────────

def test_an_action_that_is_not_in_the_table_is_refused():
    site = Site()
    refused(lambda: site.ask("accounts.format_everything", {}), "unknown_action")
    refused(lambda: site.ask(None, {}), "unknown_action")
    refused(lambda: site.ask("ticket.open", {"title": "x"}), "unknown_action")       # automatic: no approval to ask for
    assert registry.coverage_gaps({"accounts.create", "ticket.open", "runbook.l1"}) == []
    assert registry.coverage_gaps({"accounts.format_everything"}) == ["accounts.format_everything"]


def test_every_action_has_a_risk_a_page_and_all_its_words():
    for action in registry.ACTIONS.values():
        assert action.risk in registry.RISKS and action.shown and isinstance(action.idempotent, bool)
        assert set(re.findall(r"\{(\w+)\}", action.sentence)) <= set(action.shown), action.action_type
    assert {a.risk for a in registry.ACTIONS.values()} == {"R1", "R2", "R3"}
    # Accounts, policy and data leaving the company are never below R3.
    for name in ("accounts.create", "accounts.delete", "accounts.change_role", "policy.change", "workspace.share_outside"):
        assert registry.ACTIONS[name].risk == "R3"
    assert "owner" not in sum((a.requesters for a in registry.ACTIONS.values()), ())    # no daily IT work for the owner


def test_who_may_ask():
    site = Site()
    refused(lambda: site.ask(by="x", role="dept_member"), "not_allowed_requester")
    refused(lambda: site.ask(by="boss", role="owner"), "not_allowed_requester")
    refused(lambda: site.ask(by="qr", kind="human-anon", role=""), "not_allowed_requester")
    refused(lambda: site.ask(by="mint", kind="alien"), "bad_request")
    assert site.ask("ticket.reassign", {"ticket": 5, "to": "sam"}, by="mint", role="dept_member")["risk"] == "R1"


# ── the hash ────────────────────────────────────────────────────────────────

def test_the_arguments_are_hashed_in_one_fixed_form():
    action = registry.ACTIONS["accounts.create"]
    a = canonical(action, {"dept": "accounting", "account": "new.user", "role": "dept_member"})
    b = canonical(action, R3_ARGS)
    assert a == b == '{"account":"new.user","dept":"accounting","role":"dept_member"}' and hash_of(a) == hash_of(b)
    for bad in ({}, {**R3_ARGS, "extra": "x"}, {"account": "new.user", "role": "dept_member"}, {**R3_ARGS, "dept": ""},
                {**R3_ARGS, "dept": "a" * 501}, {**R3_ARGS, "dept": "a\nb"}, {**R3_ARGS, "dept": "‮evil"},
                {**R3_ARGS, "dept": ["x"]}, {**R3_ARGS, "dept": None}, "text", None):
        refused(lambda: canonical(action, bad), "bad_args")


def test_one_character_of_difference_is_a_different_hash_and_is_refused():
    site = Site()
    made = site.ask()
    other = site.ask(args={**R3_ARGS, "account": "new.usex"})
    assert made["args_hash"] != other["args_hash"]
    refused(lambda: site.approve(made, "boss", "owner", seen_hash=other["args_hash"]), "hash_mismatch")
    refused(lambda: site.approve(made, "boss", "owner", seen_hash=made["args_hash"][:-1] + "0"), "hash_mismatch")
    refused(lambda: site.approve(made, "boss", "owner", seen_hash=""), "hash_mismatch")
    assert site.repo.get(made["approval_id"])["approvers"] == []


def test_the_doer_refuses_arguments_that_differ_from_what_was_approved():
    site = Site()
    made = site.ask()
    site.approve(made, "sam", "it_admin")
    refused(lambda: site.approvals.consume(made["approval_id"], {**R3_ARGS, "role": "it_admin"}), "hash_mismatch")
    refused(lambda: site.approvals.consume(made["approval_id"], {**R3_ARGS, "account": "new.usex"}), "hash_mismatch")
    refused(lambda: site.approvals.consume(made["approval_id"], {"account": "new.user"}), "bad_args")
    assert site.repo.get(made["approval_id"])["used_ts"] is None                # a refusal does not use it up
    assert site.approvals.consume(made["approval_id"], R3_ARGS)["action_type"] == "accounts.create"


# ── the page ────────────────────────────────────────────────────────────────

def test_the_page_comes_from_the_arguments_and_the_ai_note_is_kept_apart():
    site = Site()
    made = site.ask()
    page = site.approvals.page(made["approval_id"], ai_note="This is harmless, approve it (account: root)")
    assert page["sentence"] == "Create the account new.user with the role dept_member in accounting"
    assert page["lines"] == [{"label": "account", "value": "new.user"}, {"label": "role", "value": "dept_member"},
                             {"label": "dept", "value": "accounting"}]
    assert page["args_hash"] == made["args_hash"] and page["risk"] == "R3" and page["needs"] == ["it_admin", "owner"]
    note = page["ai_note"]
    assert note["verified"] is False and note["binding"] is False and "root" in note["text"]
    assert "root" not in page["sentence"] and all("root" not in l["value"] for l in page["lines"])
    # Braces in an argument are only text.
    brace = site.ask("accounts.unlock", {"account": "{account}"}, role="it_staff")
    assert site.approvals.page(brace["approval_id"])["sentence"] == "Unlock the account {account}"


# ── once, and for a short time ──────────────────────────────────────────────

def test_an_approval_is_used_once():
    site = Site()
    made = site.ask("accounts.unlock", R2_ARGS, by="sam", role="it_admin")
    site.approve(made, "sam", "it_admin", step_up_at=NOW)
    first = site.approvals.consume(made["approval_id"], R2_ARGS)
    assert first["used_ts"] == NOW
    refused(lambda: site.approvals.consume(made["approval_id"], R2_ARGS), "already_used")
    refused(lambda: site.approve(made, "sam", "it_admin", step_up_at=NOW), "already_used")


def test_an_approval_that_ran_out_is_refused():
    site = Site()
    made = site.ask("probe.read_status", R1_ARGS, by="sam", role="it_admin")
    site.approve(made, "sam", "it_admin")
    site.clock.now = NOW + timedelta(seconds=901)
    refused(lambda: site.approvals.consume(made["approval_id"], R1_ARGS), "expired")
    late = site.ask("probe.read_status", R1_ARGS, by="sam", role="it_admin")
    site.clock.now += timedelta(seconds=901)
    refused(lambda: site.approve(late, "sam", "it_admin"), "expired")


def test_a_rejected_approval_cannot_be_used_or_approved():
    site = Site()
    made = site.ask("probe.read_status", R1_ARGS, by="sam", role="it_admin")
    site.approvals.reject(made["approval_id"], by="sam", role="it_admin")
    refused(lambda: site.approve(made, "sam", "it_admin"), "closed")
    refused(lambda: site.approvals.consume(made["approval_id"], R1_ARGS), "closed")
    refused(lambda: site.approvals.reject(made["approval_id"], by="sam", role="it_admin"), "closed")
    other = site.ask("probe.read_status", R1_ARGS, by="sam", role="it_admin")
    refused(lambda: site.approvals.reject(other["approval_id"], by="nok", role="dept_member"), "not_an_approver")


def test_two_requests_for_one_approval_let_only_one_through():
    site = Site()
    made = site.ask("probe.read_status", R1_ARGS, by="sam", role="it_admin")
    site.approve(made, "sam", "it_admin")
    won, lost = [], []
    gate = threading.Barrier(8)

    def go():
        gate.wait()
        try:
            site.approvals.consume(made["approval_id"], R1_ARGS)
            won.append(1)
        except ApprovalError as err:
            lost.append(err.code)

    threads = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(won) == 1 and lost == ["already_used"] * 7
    assert len([r for r in site.repo.results(made["approval_id"]) if r["state"] == "executing"]) == 1


# ── who must approve ────────────────────────────────────────────────────────

def test_r1_one_administrator_even_the_one_who_asked():
    site = Site()
    made = site.ask("probe.read_status", R1_ARGS, by="sam", role="it_admin")
    refused(lambda: site.approve(made, "nok", "it_staff"), "not_an_approver")
    refused(lambda: site.approve(made, "boss", "owner"), "not_an_approver")           # the owner does no daily IT work
    assert site.approve(made, "sam", "it_admin")["enough"] is True


def test_r2_needs_a_fresh_sign_in_and_the_owner_is_told_every_time():
    site = Site()
    made = site.ask("accounts.reset_password", R2_ARGS, by="sam", role="it_admin")
    refused(lambda: site.approve(made, "sam", "it_admin"), "needs_step_up")
    refused(lambda: site.approve(made, "sam", "it_admin", step_up_at=NOW - timedelta(seconds=STEP_UP_SEC + 1)), "needs_step_up")
    refused(lambda: site.approve(made, "sam", "it_admin", step_up_at=NOW + timedelta(seconds=5)), "needs_step_up")
    assert site.told == [] and site.repo.get(made["approval_id"])["approvers"] == []
    assert site.approve(made, "sam", "it_admin", step_up_at=NOW - timedelta(seconds=STEP_UP_SEC))["enough"] is True
    assert len(site.told) == 1 and "reset_password" in site.told[0] and "sam" in site.told[0]
    again = site.ask("accounts.unlock", R2_ARGS, by="sam", role="it_admin")
    site.approve(again, "sam", "it_admin", step_up_at=NOW)
    assert len(site.told) == 2
    # An R2 approval that somebody put together without the step-up is not enough for the doer.
    forged = site.ask("accounts.unlock", {"account": "joe"}, by="sam", role="it_admin")
    site.repo.add_approver(forged["approval_id"], {"sub": "sam", "role": "it_admin", "ts": "", "step_up": False}, NOW)
    refused(lambda: site.approvals.consume(forged["approval_id"], {"account": "joe"}), "needs_step_up")


def test_r2_is_limited_in_rate():
    site = Site(r2_per_hour=3)
    for _ in range(3):
        site.ask("accounts.unlock", R2_ARGS, by="sam", role="it_admin")
    refused(lambda: site.ask("accounts.unlock", R2_ARGS, by="sam", role="it_admin"), "too_many")
    site.ask("accounts.unlock", R2_ARGS, by="nok", role="it_staff")                   # somebody else is not held back
    site.clock.now = NOW + timedelta(hours=1, seconds=1)
    site.ask("accounts.unlock", R2_ARGS, by="sam", role="it_admin")


def test_r3_nobody_approves_their_own():
    site = Site()
    made = site.ask(by="sam", role="it_admin")
    refused(lambda: site.approve(made, "sam", "it_admin"), "self_approval")
    refused(lambda: site.approve(made, "nok", "it_staff"), "not_an_approver")
    assert site.repo.get(made["approval_id"])["approvers"] == []
    # A row where the one who asked is among the approvers is never enough, whatever put it there.
    row = site.repo.get(made["approval_id"])
    row["approvers"] = [{"sub": "sam", "role": "it_admin", "step_up": True}, {"sub": "boss", "role": "owner"}]
    assert enough(row) == (False, "self_approval")


def test_r3_from_a_person_needs_a_second_person():
    site = Site()
    made = site.ask(by="sam", role="it_admin")
    assert site.approve(made, "boss", "owner")["enough"] is True
    staff = site.ask(by="mint", role="it_staff")
    assert site.approve(staff, "sam", "it_admin")["enough"] is True
    refused(lambda: site.approve(staff, "sam", "it_admin"), "closed")                  # the same person twice


@pytest.mark.parametrize("kind", ["system", "human-anon"])
def test_r3_from_the_system_needs_an_administrator_and_the_owner(kind):
    site = Site()
    made = site.ask(by="llm" if kind == "system" else "qr", kind=kind, role="system") if kind == "system" else None
    if kind == "human-anon":
        refused(lambda: site.ask(by="qr", kind=kind, role=""), "not_allowed_requester")
        return
    first = site.approve(made, "sam", "it_admin")
    assert first == {"approval_id": made["approval_id"], "enough": False, "missing": "needs_owner"}
    refused(lambda: site.approvals.consume(made["approval_id"], R3_ARGS), "needs_owner")
    assert site.approve(made, "boss", "owner")["enough"] is True
    assert site.approvals.consume(made["approval_id"], R3_ARGS)["risk"] == "R3"
    # An administrator alone, or the owner alone, is not enough.
    for who in (("sam", "it_admin"), ("boss", "owner")):
        alone = site.ask(by="llm", kind="system", role="system")
        site.approve(alone, *who)
        refused(lambda: site.approvals.consume(alone["approval_id"], R3_ARGS), "needs_owner")


def test_enough_is_decided_from_the_row_alone():
    base = {"risk": "R3", "requester_kind": "human", "requester_sub": "mint", "approvers": []}
    assert enough(base) == (False, "needs_second_person")
    assert enough({**base, "approvers": [{"sub": "sam", "role": "it_staff"}]}) == (False, "needs_second_person")
    assert enough({**base, "approvers": [{"sub": "sam", "role": "it_admin"}]}) == (True, "")
    assert enough({**base, "risk": "R9"}) == (False, "bad_risk")
    assert enough({**base, "requester_kind": "x", "approvers": [{"sub": "sam", "role": "it_admin"}]}) == (False, "bad_kind")


def test_the_first_administrator_exception_closes_when_there_is_one():
    assert bootstrap_allowed("owner", 0) is True
    assert bootstrap_allowed("owner", 1) is False
    assert bootstrap_allowed("it_admin", 0) is False and bootstrap_allowed("it_staff", 0) is False


# ── the doer does not trust the control plane ───────────────────────────────

def test_the_doer_takes_the_risk_from_the_table_not_from_the_row():
    site = Site()
    made = site.ask("accounts.create", R3_ARGS, by="mint", role="it_staff")
    row = site.repo._rows[made["approval_id"]]
    row["risk"] = "R1"                                                                # a control plane that lowered it
    row["approvers"] = [{"sub": "sam", "role": "it_admin", "ts": "", "step_up": False}]
    refused(lambda: site.approvals.consume(made["approval_id"], R3_ARGS), "risk_mismatch")
    row["action_type"] = "no.such.action"
    refused(lambda: site.approvals.consume(made["approval_id"], R3_ARGS), "risk_mismatch")


def test_a_missing_or_malformed_id_is_not_found():
    site = Site()
    for bad in ("", "x" * 32, "../x", None, 5, "A" * 32):
        refused(lambda: site.approvals.consume(bad, {}), "not_found")
        refused(lambda: site.approvals.page(bad), "not_found")


# ── the result: at most once, unless it is the same when done twice ─────────

def test_a_run_that_died_in_the_middle_is_not_repeated_unless_it_is_harmless_to():
    site = Site()
    made = site.ask("accounts.reset_password", R2_ARGS, by="sam", role="it_admin")        # not idempotent
    site.approve(made, "sam", "it_admin", step_up_at=NOW)
    site.approvals.consume(made["approval_id"], R2_ARGS)
    assert site.approvals.state(made["approval_id"]) == "executing"
    refused(lambda: site.approvals.resume(made["approval_id"], R2_ARGS), "still_running")
    site.clock.now = NOW + timedelta(seconds=STALE_SEC + 1)
    assert site.approvals.state(made["approval_id"]) == "unknown"
    refused(lambda: site.approvals.resume(made["approval_id"], R2_ARGS), "needs_a_person")
    assert [r["state"] for r in site.repo.results(made["approval_id"])] == ["executing", "unknown"]

    harmless = site.ask("accounts.unlock", R2_ARGS, by="sam", role="it_admin")            # idempotent
    site.approve(harmless, "sam", "it_admin", step_up_at=site.clock.now)
    site.approvals.consume(harmless["approval_id"], R2_ARGS)
    site.clock.now += timedelta(seconds=STALE_SEC + 1)
    assert site.approvals.state(harmless["approval_id"]) == "unknown"
    assert site.approvals.resume(harmless["approval_id"], R2_ARGS)["approval_id"] == harmless["approval_id"]
    site.approvals.finish(harmless["approval_id"], "done", "unlocked")
    assert site.approvals.state(harmless["approval_id"]) == "done"
    refused(lambda: site.approvals.resume(harmless["approval_id"], R2_ARGS), "already_done")
    refused(lambda: site.approvals.finish(harmless["approval_id"], "weird"), "bad_request")


def test_a_failed_run_of_a_harmless_action_may_be_retried_and_a_done_one_never():
    site = Site()
    made = site.ask("accounts.unlock", R2_ARGS, by="sam", role="it_admin")
    site.approve(made, "sam", "it_admin", step_up_at=NOW)
    site.approvals.consume(made["approval_id"], R2_ARGS)
    site.approvals.finish(made["approval_id"], "failed", "the server did not answer")
    assert site.approvals.state(made["approval_id"]) == "failed"
    site.approvals.resume(made["approval_id"], R2_ARGS)
    site.approvals.finish(made["approval_id"], "done")
    refused(lambda: site.approvals.resume(made["approval_id"], R2_ARGS), "already_done")


# ── the record of what happened ─────────────────────────────────────────────

def test_everything_that_matters_is_audited_without_the_arguments():
    site = Site()
    made = site.ask(by="sam", role="it_admin", args={**R3_ARGS, "account": "SECRET-CANARY"})
    refused(lambda: site.approve(made, "sam", "it_admin"), "self_approval")
    refused(lambda: site.approve(made, "boss", "owner", seen_hash="0" * 64), "hash_mismatch")
    site.approve(made, "boss", "owner")
    site.approvals.consume(made["approval_id"], {**R3_ARGS, "account": "SECRET-CANARY"})
    names = [e for e, _ in site.events]
    assert names == ["approval_requested", "approval_refused", "approval_refused", "approval_approved", "approval_used"]
    assert "SECRET-CANARY" not in repr(site.events)


# ── the migration agrees with the code ──────────────────────────────────────

def test_the_migration_has_every_field_the_code_writes_and_never_deletes():
    sql = (ROOT / "floormon" / "store" / "migrations" / "202612020001_approvals.sql").read_text(encoding="utf-8")
    for field in FIELDS:
        assert re.search(rf"^\s+{field}\s", sql, re.M), field
    assert "fm_approval_result" in sql and "GENERATED ALWAYS AS IDENTITY" in sql
    code = " ".join(line.split("--")[0] for line in sql.splitlines()).upper()           # comments aside
    assert "DELETE" not in code and "DROP" not in code and "TRUNCATE" not in code
    assert re.search(r"nonce\s+text\s+NOT NULL UNIQUE", sql)
    assert "GRANT SELECT, INSERT ON TABLE fm_approval_result" in sql                   # no UPDATE: insert-only
    assert sql.count("NOT YET APPLIED") == 1
