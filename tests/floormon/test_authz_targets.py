"""
tests/floormon/test_authz_targets.py
------------------------------------
Who may do which action to which target (T-62): default deny, the reach of each role, other
departments refused, a target that is named in words and fits more than one thing refused instead
of guessed, and the same question asked again when the doer acts, because the person or the target
may have changed while the approval waited.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_authz_targets.py -q
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from floormon.approvals.service import names_the_target

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo as AccountRepo
from floormon.accounts.service import AccountService
from floormon.approvals import registry
from floormon.approvals.repo import MemoryRepo
from floormon.approvals.service import ApprovalError, Approvals
from floormon.authz import AccountsDirectory, Authz, AuthzError, Person, Target, approval_hooks, rule_gaps
from floormon.authz.core import RULES

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)


class Book:
    """A small directory that tests can change under the approval's feet."""

    def __init__(self):
        self.people = {
            "sam": Person("sam", "it_admin", "it"), "ann": Person("ann", "it_staff", "it"),
            "mint": Person("mint", "dept_member", "accounting"), "nok": Person("nok", "dept_member", "sales"),
            "boss": Person("boss", "owner", ""), "gone": Person("gone", "it_staff", "it", active=False),
        }
        self.things = {
            ("account", "mint"): Target("account", "mint", "accounting", "mint", "dept_member"),
            ("account", "nok"): Target("account", "nok", "sales", "nok", "dept_member"),
            ("account", "boss"): Target("account", "boss", "", "boss", "owner"),
            ("account", "sam"): Target("account", "sam", "it", "sam", "it_admin"),
            ("account", "old"): Target("account", "old", "sales", "old", "dept_member", active=False),
            ("ticket", "7"): Target("ticket", "7", "accounting", "mint"),
            ("ticket", "8"): Target("ticket", "8", "sales", "nok"),
            ("device", "sw-core"): Target("device", "sw-core"),
            ("service", "files-1"): Target("service", "files-1"),
            ("policy", "mail"): Target("policy", "mail"),
            ("file", "budget"): Target("file", "budget", "accounting", "mint"),
            ("file", "plan"): Target("file", "plan", "it", "ann"),
        }
        self.names = {"account": {"mint": ["mint"], "somchai": ["mint", "nok"], "nok": ["nok"]}}

    def person(self, sub):
        return self.people.get(sub)

    def get(self, kind, ident):
        return self.things.get((kind, ident))

    def find(self, kind, text):
        return [self.things[(kind, i)] for i in self.names.get(kind, {}).get(text, [])]


def refused(call, code):
    with pytest.raises((AuthzError, ApprovalError)) as err:
        call()
    assert err.value.code == code, err.value.code


# ── the table covers every action ───────────────────────────────────────────

def test_every_action_in_the_approval_table_has_a_rule():
    assert rule_gaps() == []
    for name, rule in RULES.items():
        assert name in registry.ACTIONS
        assert rule.reach and set(rule.reach.values()) <= {"self", "dept", "any"}
        assert rule.kind == registry.ACTIONS[name].target_kind or name == "workspace.restart_service"
        assert "owner" not in rule.reach and "dept_member" not in rule.reach or name == "ticket.reassign" or name.startswith("gate.")
        # Whoever may ask must also be somebody the approval table lets ask.
        for role in rule.reach:
            assert role in registry.ACTIONS[name].requesters, (name, role)


def test_an_action_without_a_rule_is_denied():
    authz = Authz(Book())
    refused(lambda: authz.check("sam", "accounts.format_everything", "account:mint"), "no_rule")
    refused(lambda: authz.check("sam", None, "account:mint"), "no_rule")
    refused(lambda: authz.resolve("nope", "mint"), "no_rule")


# ── reach by role and department ────────────────────────────────────────────

@pytest.mark.parametrize("who", ["sam", "ann"])
@pytest.mark.parametrize("action, ref", [
    ("accounts.unlock", "account:mint"), ("accounts.unlock", "account:nok"),            # any department
    ("accounts.reset_password", "account:nok"), ("accounts.suspend", "account:mint"),
    ("probe.read_status", "device:sw-core"), ("workspace.restart_service", "service:files-1"),
    ("ticket.reassign", "ticket:7"), ("ticket.reassign", "ticket:8")])
def test_it_reaches_any_department(who, action, ref):
    assert Authz(Book()).check(who, action, ref).ref == ref


def test_a_department_member_reaches_only_what_is_theirs():
    authz = Authz(Book())
    assert authz.check("mint", "ticket.reassign", "ticket:7").ref == "ticket:7"
    refused(lambda: authz.check("mint", "ticket.reassign", "ticket:8"), "not_yours")      # another department
    refused(lambda: authz.check("nok", "ticket.reassign", "ticket:7"), "not_yours")
    for action, ref in (("accounts.unlock", "account:mint"), ("accounts.create", "account:newbie"),
                        ("policy.change", "policy:mail"), ("probe.read_status", "device:sw-core")):
        refused(lambda: authz.check("mint", action, ref), "role_not_allowed")


def test_department_scope_stops_at_the_department():
    authz = Authz(Book())
    assert authz.check("ann", "workspace.share_outside", "file:plan").ref == "file:plan"   # IT staff: own department
    refused(lambda: authz.check("ann", "workspace.share_outside", "file:budget"), "other_department")
    assert authz.check("sam", "workspace.share_outside", "file:budget").ref == "file:budget"
    book = Book()
    book.things[("file", "orphan")] = Target("file", "orphan")                            # belongs to no department
    refused(lambda: Authz(book).check("ann", "workspace.share_outside", "file:orphan"), "other_department")


def test_only_an_administrator_changes_policy_or_offboards():
    authz = Authz(Book())
    assert authz.check("sam", "policy.change", "policy:mail").ref == "policy:mail"
    refused(lambda: authz.check("ann", "policy.change", "policy:mail"), "role_not_allowed")
    refused(lambda: authz.check("ann", "offboarding.run", "account:mint"), "role_not_allowed")
    refused(lambda: authz.check("boss", "policy.change", "policy:mail"), "role_not_allowed")   # the owner does no IT work


def test_the_owners_account_and_administrator_roles_are_protected():
    authz = Authz(Book())
    for action in ("accounts.unlock", "accounts.reset_password", "accounts.suspend", "accounts.delete", "offboarding.run"):
        refused(lambda: authz.check("sam", action, "account:boss"), "protected_target")
    refused(lambda: authz.check("sam", "accounts.change_role", "account:sam"), "protected_target")
    assert authz.check("sam", "accounts.change_role", "account:mint").ref == "account:mint"


def test_a_person_who_is_gone_or_unknown_asks_nothing():
    authz = Authz(Book())
    refused(lambda: authz.check("gone", "accounts.unlock", "account:mint"), "requester_unknown")
    refused(lambda: authz.check("ghost", "accounts.unlock", "account:mint"), "requester_unknown")
    refused(lambda: authz.check(None, "accounts.unlock", "account:mint"), "requester_unknown")


def test_a_target_has_to_be_a_real_one_of_the_right_kind():
    authz = Authz(Book())
    for bad in (None, 5, "", "mint", "account", "account:", "account:../x", "account:a b", "Account:mint",
                "device:sw-core", "account:" + "x" * 81):
        refused(lambda: authz.check("sam", "accounts.unlock", bad), "bad_target")
    refused(lambda: authz.check("sam", "accounts.unlock", "account:nobody"), "unknown_target")
    refused(lambda: authz.check("sam", "accounts.unlock", "account:old"), "target_not_active")   # nothing to unlock
    assert authz.check("sam", "accounts.suspend", "account:old").ref == "account:old"            # but it can be settled


# ── words become one known thing, or nothing ────────────────────────────────

def test_a_name_that_fits_more_than_one_is_refused_not_guessed():
    authz = Authz(Book())
    assert authz.resolve("accounts.unlock", "mint") == "account:mint"
    assert authz.resolve("accounts.unlock", "  mint ") == "account:mint"
    refused(lambda: authz.resolve("accounts.unlock", "somchai"), "ambiguous_target")
    refused(lambda: authz.resolve("accounts.unlock", "nobody"), "unknown_target")
    for bad in (None, "", "   ", 5, "x" * 201):
        refused(lambda: authz.resolve("accounts.unlock", bad), "bad_target")


# ── asked again when the doer acts ──────────────────────────────────────────

def made(book, kind="human", by="sam", action="accounts.unlock", args=None, ref="account:mint", role="it_admin"):
    before, again = approval_hooks(Authz(book))
    approvals = Approvals(MemoryRepo(), clock=lambda: NOW, authorize=before, reauthorize=again)
    row = approvals.request(requester_sub=by, requester_kind=kind, requester_role=role, action_type=action,
                            args=args if args is not None else {"account": "mint"}, target_ref=ref)
    return approvals, row


def test_a_request_for_a_target_the_requester_may_not_touch_is_refused_up_front():
    book = Book()
    before, again = approval_hooks(Authz(book))
    approvals = Approvals(MemoryRepo(), clock=lambda: NOW, authorize=before, reauthorize=again)
    ask = lambda **k: approvals.request(requester_sub="mint", requester_kind="human", requester_role="dept_member",  # noqa: E731
                                        action_type="ticket.reassign", args={"ticket": 8, "to": "sam"}, **k)
    refused(lambda: ask(target_ref="ticket:8"), "target_not_yours")
    refused(lambda: ask(target_ref=""), "target_bad_target")
    refused(lambda: ask(target_ref="ticket:999"), "target_unknown_target")
    assert approvals.request(requester_sub="mint", requester_kind="human", requester_role="dept_member",
                             action_type="ticket.reassign", args={"ticket": 7, "to": "sam"}, target_ref="ticket:7")["risk"] == "R1"


def test_the_target_moves_to_another_department_while_the_approval_waits():
    book = Book()
    approvals, row = made(book, by="mint", role="dept_member", action="ticket.reassign",
                          args={"ticket": 7, "to": "sam"}, ref="ticket:7")
    approvals.approve(row["approval_id"], approver_sub="sam", approver_role="it_admin", seen_hash=row["args_hash"])
    book.things[("ticket", "7")] = Target("ticket", "7", "sales", "nok")                    # now somebody else's
    refused(lambda: approvals.consume(row["approval_id"], {"ticket": 7, "to": "sam"}), "target_not_yours")
    assert approvals._repo.get(row["approval_id"])["used_ts"] is None                       # the approval is not burnt


def test_the_requester_loses_their_role_while_the_approval_waits():
    book = Book()
    approvals, row = made(book, action="accounts.unlock", ref="account:mint", by="ann", role="it_staff")
    approvals.approve(row["approval_id"], approver_sub="sam", approver_role="it_admin", seen_hash=row["args_hash"],
                      step_up_at=NOW)
    book.people["ann"] = Person("ann", "dept_member", "it")
    refused(lambda: approvals.consume(row["approval_id"], {"account": "mint"}), "target_role_not_allowed")
    book.people["ann"] = Person("ann", "it_staff", "it", active=False)
    refused(lambda: approvals.consume(row["approval_id"], {"account": "mint"}), "target_requester_unknown")
    book.people["ann"] = Person("ann", "it_staff", "it")
    assert approvals.consume(row["approval_id"], {"account": "mint"})["action_type"] == "accounts.unlock"


def test_the_target_is_deleted_or_becomes_protected_while_it_waits():
    book = Book()
    approvals, row = made(book, by="sam")
    approvals.approve(row["approval_id"], approver_sub="sam", approver_role="it_admin", seen_hash=row["args_hash"],
                      step_up_at=NOW)
    book.things[("account", "mint")] = Target("account", "mint", "accounting", "mint", "owner")
    refused(lambda: approvals.consume(row["approval_id"], {"account": "mint"}), "target_protected_target")
    del book.things[("account", "mint")]
    refused(lambda: approvals.consume(row["approval_id"], {"account": "mint"}), "target_unknown_target")


def test_what_the_system_asks_is_checked_against_the_target_only():
    book = Book()
    approvals, row = made(book, kind="system", by="auto", role="system", action="accounts.unlock")
    assert row["requester_kind"] == "system"
    before, _ = approval_hooks(Authz(book))
    refused(lambda: before("auto", "system", "accounts.unlock", "account:boss"), "target_protected_target")
    refused(lambda: before("auto", "system", "accounts.unlock", "account:nobody"), "target_unknown_target")
    refused(lambda: before("auto", "system", "accounts.unlock", "device:sw-core"), "target_bad_target")


# ── on the real account service ─────────────────────────────────────────────

def test_the_account_directory_reads_the_real_accounts(monkeypatch):
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    accounts = AccountService(AccountRepo())
    boss = accounts.create_first_owner("boss", "Boss", "owner-test-pass-71")
    for name, role, dept in (("sam", "it_admin", "it"), ("mint", "dept_member", "accounting"),
                             ("mint2", "dept_member", "accounting")):
        accounts.create_user(boss, username=name, name="Same Name" if name.startswith("mint") else name.title(),
                             role=role, dept=dept, password="staff-test-pass-54")
    authz = Authz(AccountsDirectory(accounts))
    assert authz.check("sam", "accounts.unlock", "account:mint").dept == "accounting"
    assert authz.resolve("accounts.unlock", "Sam") == "account:sam"
    refused(lambda: authz.resolve("accounts.unlock", "same name"), "ambiguous_target")     # two accounts, one name
    refused(lambda: authz.check("sam", "accounts.unlock", "account:boss"), "protected_target")
    refused(lambda: authz.check("mint", "accounts.unlock", "account:mint"), "role_not_allowed")
    accounts.repo.update_user("mint", status="disabled")
    refused(lambda: authz.check("sam", "accounts.unlock", "account:mint"), "target_not_active")
    refused(lambda: authz.check("mint", "ticket.reassign", "ticket:1"), "unknown_target")


def test_creating_an_account_needs_a_free_valid_name():
    authz = Authz(Book())
    assert authz.check("sam", "accounts.create", "account:newbie").ref == "account:newbie"
    refused(lambda: authz.check("sam", "accounts.create", "account:mint"), "already_exists")
    refused(lambda: authz.check("sam", "accounts.create", "account:Bad Name"), "bad_target")
    assert authz.resolve("accounts.create", "  NewBie ") == "account:newbie"
    refused(lambda: authz.resolve("accounts.create", "mint"), "already_exists")
    refused(lambda: authz.resolve("accounts.create", "9lives"), "bad_target")
    refused(lambda: authz.recheck("sam", "accounts.create", "account:mint"), "already_exists")   # taken while it waited


def test_every_action_names_the_argument_that_is_its_target():
    from floormon.authz.core import TARGET_ARG
    assert set(TARGET_ARG) == set(registry.ACTIONS)
    for name, arg in TARGET_ARG.items():
        assert arg in registry.ACTIONS[name].shown, name


def test_the_target_that_was_checked_is_the_one_in_the_arguments():
    refused(lambda: made(Book(), args={"account": "somebody.else"}, ref="account:mint"), "target_mismatch")
    refused(lambda: made(Book(), args={}, ref="account:mint"), "bad_args")


def test_a_stored_target_that_no_longer_matches_the_arguments_is_not_used():
    approvals, row = made(Book())
    kept = approvals._get(row["approval_id"])
    assert names_the_target("accounts.unlock", kept["args_canonical"], "account:mint")
    assert not names_the_target("accounts.unlock", kept["args_canonical"], "account:sam")
