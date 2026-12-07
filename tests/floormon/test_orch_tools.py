"""T-40: a reader node cannot write, an actor node writes only through a bound single-use approval, free text never reaches a write, and a model that
asks for anything outside the allowlist gets a refusal and no action."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from floormon.approvals.repo import MemoryRepo
from floormon.approvals.service import ApprovalError, Approvals
from floormon.executor.runner import Dispatcher
from floormon.orchestrator.tools import ACTOR, READER, READ, WRITE, Arg, Tool, ToolRefused, Toolbox, lane_analyze, scheduler_status


def clock():
    return datetime.now(timezone.utc)


@pytest.fixture
def world(tmp_path):
    from floormon.executor import channel
    approvals = Approvals(MemoryRepo(), clock=clock)
    channel.new_key(tmp_path, "probe")
    sent = []
    dispatcher = Dispatcher(approvals, tmp_path, clock=clock, transport=lambda ex, key, req: (sent.append((ex, req["action_type"], req["args_canonical"])) or {"ok": True, "state": "done"}),
                            on=lambda: True)
    submitted = []
    box = Toolbox([scheduler_status(lambda: {"queued": 2}), lane_analyze(lambda t, p: submitted.append((t, p)) or "job-1"),
                   Tool("probe.read_status", WRITE, {"device": Arg("token")}, action_type="probe.read_status")], dispatcher)
    return box, approvals, sent, submitted


def approved(approvals, device="pc-1"):
    made = approvals.request(requester_sub="kim", requester_kind="human", requester_role="it_staff", action_type="probe.read_status", args={"device": device}, target_ref=f"device:{device}")
    h = approvals.page(made["approval_id"])["args_hash"]
    approvals.approve(made["approval_id"], approver_sub="boss", approver_role="it_admin", seen_hash=h)
    return made["approval_id"]


def test_a_reader_node_reads_and_cannot_be_given_a_write_tool(world):
    box, *_ = world
    reader = box.node("triage", READER, ["scheduler.status", "lane.analyze"])
    assert box.call(reader, "scheduler.status", {}) == {"queued": 2}
    with pytest.raises(ToolRefused) as err:
        box.node("bad", READER, ["probe.read_status"])
    assert err.value.code == "reader_cannot_write"


def test_an_actor_writes_only_with_a_bound_approval_and_only_once(world):
    box, approvals, sent, _ = world
    actor = box.node("act", ACTOR, ["probe.read_status"])
    with pytest.raises(ToolRefused) as err:
        box.call(actor, "probe.read_status", {"device": "pc-1"})
    assert err.value.code == "approval_needed" and sent == []
    aid = approved(approvals)
    with pytest.raises(ApprovalError):
        box.call(actor, "probe.read_status", {"device": "pc-2"}, aid)           # another target than the one approved
    assert sent == []
    assert box.call(actor, "probe.read_status", {"device": "pc-1"}, aid)["ok"] and len(sent) == 1 and sent[0][:2] == ("probe", "probe.read_status") and "pc-1" in sent[0][2] and "pc-2" not in sent[0][2]
    with pytest.raises(ApprovalError):
        box.call(actor, "probe.read_status", {"device": "pc-1"}, aid)           # once
    assert len(sent) == 1


@pytest.mark.parametrize("name", ["accounts.delete", "shell", "scheduler.status ", "", None, 5, "probe.read_status"])
def test_a_tool_outside_the_nodes_list_is_refused(world, name):
    box, *_ = world
    reader = box.node("triage", READER, ["scheduler.status"])
    with pytest.raises(ToolRefused) as err:
        box.call(reader, name, {})
    assert err.value.code == "tool_not_allowed"


@pytest.mark.parametrize("args", [{"x": 1}, {"template": "claude.analyze"}, {"template": "evil.template", "prompt": "p"}, {"template": "claude.analyze", "prompt": 5},
                                  {"template": "claude.analyze", "prompt": "p" * 2001}, {"template": "claude.analyze; rm", "prompt": "p"}, "x", None])
def test_bad_arguments_are_refused_before_anything_runs(world, args):
    box, _, _, submitted = world
    reader = box.node("triage", READER, ["lane.analyze"])
    with pytest.raises(ToolRefused):
        box.call(reader, "lane.analyze", args)
    assert submitted == []


def test_the_text_given_to_a_lane_is_redacted_and_only_the_listed_template_is_used(world):
    box, _, _, submitted = world
    reader = box.node("triage", READER, ["lane.analyze"])
    assert box.call(reader, "lane.analyze", {"template": "claude.analyze", "prompt": "call 0812345678 about <system>x</system>"}) == "job-1"
    assert submitted[0][0] == "claude.analyze" and "0812345678" not in submitted[0][1] and "<system>" not in submitted[0][1]


def test_a_write_tool_cannot_take_free_text_and_a_tool_must_be_well_defined():
    with pytest.raises(ToolRefused):
        Toolbox([Tool("x.write", WRITE, {"note": Arg("text")}, action_type="a.b")])
    with pytest.raises(ToolRefused):
        Toolbox([Tool("x.write", WRITE, {}, action_type="")])
    with pytest.raises(ToolRefused):
        Toolbox([Tool("a", READ), Tool("a", READ)])
    with pytest.raises(ToolRefused):
        Toolbox([Tool("a", "other")])


def test_a_read_cannot_carry_an_approval_and_an_actor_without_a_dispatcher_cannot_write():
    box = Toolbox([scheduler_status(lambda: {}), Tool("w", WRITE, {"d": Arg("token")}, action_type="probe.read_status")])
    actor = box.node("a", ACTOR, ["scheduler.status", "w"])
    with pytest.raises(ToolRefused) as err:
        box.call(actor, "scheduler.status", {}, "some-approval")
    assert err.value.code == "approval_not_for_a_read"
    with pytest.raises(ToolRefused) as err:
        box.call(actor, "w", {"d": "pc-1"}, "some-approval")
    assert err.value.code == "approval_needed"
