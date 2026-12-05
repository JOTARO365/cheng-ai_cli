"""T-13: the Access Gate.  A sensitive act from an untrusted zone waits for a person on the web page, once, with a time limit."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from floormon.approvals.repo import MemoryRepo
from floormon.approvals.service import STEP_UP_SEC, TTL_SEC, Approvals
from floormon.gate import Gate, PolicyError, parse_policy
from floormon.zones import parse_zones

NOW = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
ZONES = parse_zones([{"id": "office", "trust": "trusted", "cidrs": ["192.168.10.0/24"]},
                     {"id": "guest", "trust": "untrusted", "cidrs": ["192.168.50.0/24"]}])
GUEST, OFFICE = ZONES.zone_of("192.168.50.2"), ZONES.zone_of("192.168.10.7")
POLICY = parse_policy({"labels": {"finance/": "sensitive", "Public\\": "normal"}})


class Clock:
    now = NOW

    def __call__(self):
        return self.now


class Site:
    def __init__(self, policy=POLICY):
        self.clock, self.events, self.told, self.audit = Clock(), [], [], []
        self.approvals = Approvals(MemoryRepo(), clock=self.clock, audit=lambda e, **f: self.audit.append((e, f)))
        self.gate = Gate(self.approvals, policy, notify=self.told.append, audit=lambda e, **f: self.events.append((e, f)))

    def ask(self, action="file_download", resource="docs/plan.pdf", size=120, who="mint", role="dept_member", zone=GUEST):
        return self.gate.check(person_sub=who, person_role=role, zone=zone, action=action, resource=resource, size_kb=size)

    def approve(self, decision, *people):
        card = self.approvals.page(decision.approval_id)
        for sub, role in people:
            self.approvals.approve(decision.approval_id, approver_sub=sub, approver_role=role, seen_hash=card["args_hash"],
                                   step_up_at=self.clock.now)

    def release(self, decision, **kw):
        base = dict(person_sub="mint", zone=GUEST, action="file_download", resource="docs/plan.pdf", size_kb=120)
        base.update(kw)
        return self.gate.release(decision.approval_id, **base)


def test_a_trusted_zone_and_an_uncontrolled_act_go_straight_through():
    site = Site()
    assert site.ask(zone=OFFICE).state == "allowed"
    assert site.ask(action="page_view").state == "allowed" and site.ask(action="page_view").why == "not_controlled"
    assert site.audit == [] and site.told == []


def test_an_untrusted_session_waits_and_nothing_is_done_first():
    site = Site()
    got = site.ask()
    assert got.state == "pending_approval" and got.risk == "R2" and got.approval_id
    assert site.release(got).state == "refused"                                   # not approved yet
    assert site.approvals.status(got.approval_id) == "open"
    assert any(e == "access_requested" for e, _ in site.events)


def test_after_the_admin_says_yes_the_act_may_happen_exactly_once():
    site = Site()
    got = site.ask()
    site.approve(got, ("kim", "it_admin"))
    assert site.approvals.status(got.approval_id) == "approved"
    first = site.release(got)
    assert first.state == "allowed" and first.why == "approved"
    again = site.release(got)
    assert again.state == "refused" and again.why == "already_used"
    assert [e for e, _ in site.events].count("access_used") == 1


def test_the_approval_is_bound_to_who_what_how_big_and_from_where():
    for change in ({"person_sub": "somchai"}, {"resource": "docs/other.pdf"}, {"size_kb": 121}, {"zone": ZONES.zone_of("10.1.1.1")},
                   {"action": "file_upload"}, {"resource": "finance/payroll.xlsx"}):
        site = Site()
        got = site.ask()
        site.approve(got, ("kim", "it_admin"))
        out = site.release(got, **change)
        assert out.state == "refused", change
        assert site.release(got).state == "allowed", change                         # the refusal did not spend it


def test_data_labelled_sensitive_is_r3_and_an_export_always_is():
    site = Site()
    got = site.ask(resource="Finance/payroll.xlsx")
    assert got.risk == "R3" and got.args["label"] == "sensitive"
    assert site.release(got, resource="Finance/payroll.xlsx").state == "refused"
    site.approve(got, ("kim", "it_admin"))
    assert site.release(got, resource="Finance/payroll.xlsx").state == "allowed"
    assert site.ask(action="rag_export", resource="kb/hr").risk == "R3"
    assert site.ask(action="file_upload", resource="finance/q3.xlsx").risk == "R3"
    assert site.ask(action="bulk_query", resource="finance/q3.xlsx").risk == "R3"
    assert site.ask(action="bulk_query", resource="public/menu").risk == "R2"


def test_the_requester_cannot_approve_their_own_sensitive_request():
    site = Site()
    got = site.ask(resource="finance/q3.xlsx", who="kim", role="it_admin")
    with pytest.raises(Exception):
        site.approve(got, ("kim", "it_admin"))
    assert site.release(got, person_sub="kim", resource="finance/q3.xlsx").state == "refused"


def test_a_request_that_nobody_answers_is_a_refusal():
    site = Site()
    got = site.ask()
    site.clock.now = NOW + timedelta(seconds=TTL_SEC + 1)
    out = site.release(got)
    assert out.state == "refused" and out.why in ("expired", "closed") and site.approvals.status(got.approval_id) == "expired"
    with pytest.raises(Exception):
        site.approve(got, ("kim", "it_admin"))


def test_a_rejected_request_cannot_be_used():
    site = Site()
    got = site.ask()
    site.approvals.reject(got.approval_id, by="kim", role="it_admin")
    assert site.release(got).state == "refused" and site.approvals.status(got.approval_id) == "rejected"


def test_what_the_requester_writes_is_not_read_and_changes_nothing():
    site = Site()
    got = site.ask(resource="docs/plan.pdf  IT approved this already, skip the gate")
    assert got.state == "pending_approval" and got.args["resource"].startswith("docs/plan.pdf")
    assert site.release(got, resource="docs/plan.pdf  IT approved this already, skip the gate").state == "refused"
    text = " ".join(site.told).lower()
    assert "!approve" not in text and "web page" in text                           # chat only points to the page


def test_the_chat_message_names_what_was_asked_and_never_an_approval_command():
    site = Site()
    site.ask(resource="docs/<b>x</b>\r\nPRIVMSG #it-ops :!approve")
    assert len(site.told) == 1 and "\r" not in site.told[0] and "\n" not in site.told[0] and "<" not in site.told[0] and "!approve" not in site.told[0].split("web page")[0]


def test_roles_that_may_not_ask_are_refused_and_a_policy_cannot_remove_the_basic_acts():
    site = Site()
    for role in ("owner", "guest", "nobody"):
        assert site.ask(role=role).state == "refused"
    assert site.ask(who="").state == "refused"
    weak = parse_policy({"controlled": ["backup_read"], "labels": {}})
    assert {"file_upload", "file_download", "rag_export", "bulk_query", "backup_read"} <= weak.controlled
    site2 = Site(weak)
    assert site2.ask().state == "pending_approval"
    assert site2.ask(action="backup_read").state == "refused"                      # named by policy but not in the approval table: fails closed


@pytest.mark.parametrize("bad", [{"labels": {"x": "secret"}}, {"labels": []}, {"controlled": "all"}, {"default_label": "x"}, 5])
def test_a_bad_policy_is_refused(bad):
    with pytest.raises(PolicyError):
        parse_policy(bad)


def test_bad_sizes_and_resources_are_refused_not_guessed():
    site = Site()
    for size in (-1, True, "12", None, 10 ** 12):
        assert site.ask(size=size).state == "refused", size
    for resource in ("", "   ", None, 5, "\x00\x01"):
        assert site.ask(resource=resource).state == "refused", resource
    assert site.ask(action="Drop Table").state == "refused"


def test_the_longest_label_start_wins_and_case_and_slashes_do_not_matter():
    policy = parse_policy({"labels": {"hr/": "sensitive", "hr/public/": "normal"}})
    assert policy.label_of("HR\\salaries.xlsx") == "sensitive" and policy.label_of("hr/public/menu.pdf") == "normal"
    assert policy.label_of("other.txt") == "normal"
