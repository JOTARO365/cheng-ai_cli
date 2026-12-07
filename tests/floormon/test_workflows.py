"""T-41: a workflow table is a checked file; a draft does nothing; activation and rollback are R3 approvals bound to the version and its content;
an edited file is not run; a department with no active workflow runs nothing."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from ai.providers.base import ChatResult
from floormon.approvals.repo import MemoryRepo
from floormon.approvals.service import ApprovalError, Approvals
from floormon.orchestrator.tools import ACTOR, READER, Arg, Tool, WRITE, Toolbox, scheduler_status
from floormon.orchestrator.workflows import (WorkflowError, WorkflowStore, activate, ask_model_for_a_draft, digest, request_activation, request_rollback,
                                             rollback, validate)

FLOW = {"routes": {"printer.down": [{"node": "triage", "tool": "scheduler.status"}, {"node": "act", "tool": "probe.read_status"}]}}


@pytest.fixture
def world(tmp_path):
    box = Toolbox([scheduler_status(lambda: {}), Tool("probe.read_status", WRITE, {"device": Arg("token")}, action_type="probe.read_status")])
    nodes = {"triage": box.node("triage", READER, ["scheduler.status"]), "act": box.node("act", ACTOR, ["probe.read_status"])}
    approvals = Approvals(MemoryRepo(), clock=lambda: datetime.now(timezone.utc))
    return WorkflowStore(tmp_path / "wf"), nodes, approvals


def approve(approvals, made, who="owner"):
    h = approvals.page(made["approval_id"])["args_hash"]
    approvals.approve(made["approval_id"], approver_sub=who + "1", approver_role=who, seen_hash=h)


@pytest.mark.parametrize("bad", [None, [], {}, {"routes": {}}, {"routes": []}, {"routes": {"x": []}}, {"routes": {"Bad Kind": [{"node": "triage", "tool": "scheduler.status"}]}},
                                 {"routes": {"k1": [{"node": "ghost", "tool": "scheduler.status"}]}}, {"routes": {"k1": [{"node": "triage", "tool": "probe.read_status"}]}},
                                 {"routes": {"k1": [{"node": "triage", "tool": "scheduler.status", "extra": 1}]}}, {"routes": {"k1": ["x"]}}, {"routes": {"k1": [{"node": "triage", "tool": "scheduler.status"}] * 13}},
                                 {"routes": {"k1": [{"node": "triage", "tool": "scheduler.status"}]}, "other": 1}])
def test_a_table_that_names_something_outside_the_allowlist_or_is_odd_is_refused(world, bad):
    _, nodes, _ = world
    with pytest.raises(WorkflowError):
        validate(bad, nodes)


def test_a_draft_is_a_file_and_does_nothing_and_versions_are_never_overwritten(world):
    store, nodes, _ = world
    assert store.draft("it", FLOW, nodes, "ai") == 1 and store.draft("it", FLOW, nodes) == 2
    assert store.active("it") is None and store.active_version("it") == 0
    assert store.get("it", 1) == validate(FLOW, nodes)
    with pytest.raises(WorkflowError):
        store.get("it", 9)
    for bad in ("../x", "A", "", None, "a b"):
        with pytest.raises(WorkflowError):
            store.draft(bad, FLOW, nodes)


def test_activation_is_r3_only_for_it_admin_and_has_no_effect_before_approval(world):
    store, nodes, approvals = world
    v = store.draft("it", FLOW, nodes)
    for role in ("it_staff", "dept_member", "owner"):
        with pytest.raises(ApprovalError):
            request_activation(approvals, store, requester="x", role=role, dept="it", version=v)
    made = request_activation(approvals, store, requester="kim", role="it_admin", dept="it", version=v)
    assert made["risk"] == "R3" and "digest" in approvals.page(made["approval_id"])["sentence"]
    with pytest.raises(ApprovalError):
        activate(approvals, store, made["approval_id"], "it", v)
    assert store.active("it") is None
    approve(approvals, made)
    activate(approvals, store, made["approval_id"], "it", v)
    assert store.active("it") == validate(FLOW, nodes) and store.active_version("it") == v
    with pytest.raises(ApprovalError):
        activate(approvals, store, made["approval_id"], "it", v)                  # once


def test_an_approval_for_one_version_cannot_activate_another(world):
    store, nodes, approvals = world
    v1, v2 = store.draft("it", FLOW, nodes), store.draft("it", {"routes": {"other.kind": [{"node": "triage", "tool": "scheduler.status"}]}}, nodes)
    made = request_activation(approvals, store, requester="kim", role="it_admin", dept="it", version=v1)
    approve(approvals, made)
    with pytest.raises(ApprovalError):
        activate(approvals, store, made["approval_id"], "it", v2)
    assert store.active("it") is None


def test_a_file_edited_after_approval_is_not_activated_and_not_run(world, tmp_path):
    store, nodes, approvals = world
    v = store.draft("it", FLOW, nodes)
    made = request_activation(approvals, store, requester="kim", role="it_admin", dept="it", version=v)
    approve(approvals, made)
    path = tmp_path / "wf" / "it" / f"v{v}.json"
    data = json.loads(path.read_text())
    data["workflow"]["routes"]["printer.down"].append({"node": "act", "tool": "probe.read_status"})
    path.write_text(json.dumps(data))
    with pytest.raises(ApprovalError):
        activate(approvals, store, made["approval_id"], "it", v)
    assert store.active("it") is None
    # and one that was activated and then edited is refused when read
    v2 = store.draft("it", FLOW, nodes)
    made2 = request_activation(approvals, store, requester="kim", role="it_admin", dept="it", version=v2)
    approve(approvals, made2)
    activate(approvals, store, made2["approval_id"], "it", v2)
    p2 = tmp_path / "wf" / "it" / f"v{v2}.json"
    d2 = json.loads(p2.read_text())
    d2["workflow"]["routes"]["printer.down"].pop()
    p2.write_text(json.dumps(d2))
    with pytest.raises(WorkflowError) as err:
        store.active("it")
    assert err.value.code == "changed_after_approval"


def test_rollback_is_r3_and_goes_back_to_the_version_before(world):
    store, nodes, approvals = world
    other = {"routes": {"other.kind": [{"node": "triage", "tool": "scheduler.status"}]}}
    v1, v2 = store.draft("it", FLOW, nodes), store.draft("it", other, nodes)
    with pytest.raises(WorkflowError):
        request_rollback(approvals, store, requester="kim", role="it_admin", dept="it")          # nothing before
    for v in (v1, v2):
        made = request_activation(approvals, store, requester="kim", role="it_admin", dept="it", version=v)
        approve(approvals, made)
        activate(approvals, store, made["approval_id"], "it", v)
    assert store.active_version("it") == v2
    asked = request_rollback(approvals, store, requester="kim", role="it_admin", dept="it")
    assert asked["risk"] == "R3"
    with pytest.raises(ApprovalError):
        rollback(approvals, store, asked["approval_id"], "it")
    assert store.active_version("it") == v2
    approve(approvals, asked)
    assert rollback(approvals, store, asked["approval_id"], "it") == v1 and store.active("it") == validate(FLOW, nodes)


def test_the_ai_draft_is_kept_only_if_it_passes_the_checks(world):
    store, nodes, _ = world

    class Model:
        def __init__(self, text):
            self.text = text

        def chat(self, messages, **kw):
            assert "scheduler.status" in messages[0]["content"] and "ghost" not in messages[0]["content"]
            return ChatResult(self.text, [], {"in": 1, "out": 1})

    good = ask_model_for_a_draft(Model("Here you go: " + json.dumps(FLOW)), "it", nodes, ["printer.down", "Bad Kind"])
    assert good == validate(FLOW, nodes)
    for text in ("no json", json.dumps({"routes": {"k1": [{"node": "act", "tool": "accounts.delete"}]}}), "[1]"):
        with pytest.raises(WorkflowError):
            ask_model_for_a_draft(Model(text), "it", nodes, ["k1"])


def test_the_digest_follows_the_content():
    assert digest(FLOW) == digest(json.loads(json.dumps(FLOW))) and digest(FLOW) != digest({"routes": {}})
