"""T-26 server side: on-site actions, offline sync that never overwrites the server's status, locked steps, stop_if, who can see what."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from floormon.workorder import WorkOrderError, generate
from floormon.workorder.service import WorkOrders

FLOOR = json.loads((Path(__file__).resolve().parents[2] / "floormon" / "floors" / "office1.floor.json").read_text(encoding="utf-8"))
CASE = {"id": "T-1", "title": "AP down", "detail": "x", "priority": "high", "device_id": "ap-meet"}
GUIDE = {"id": "g1", "title": "AP", "steps": "1. Check the light\n2. Reboot the access point\n3. Check the switch port", "reviewed": False}


@pytest.fixture
def svc(tmp_path):
    s = WorkOrders(tmp_path / "wo.json")
    wo = generate(CASE, FLOOR, playbook=GUIDE, new_id=lambda: "a1")
    wo["fix_steps"][2]["stop_if"] = "The port is dead"
    s.add(wo, "mint")
    return s


def op(**kw):
    return kw


def test_the_assignee_and_it_see_it_others_do_not(svc):
    assert svc.view("wo-a1", "mint", "dept_member")["wo"]["status"] == "open"
    assert svc.view("wo-a1", "kim", "it_staff")
    with pytest.raises(WorkOrderError) as err:
        svc.view("wo-a1", "someone", "dept_member")
    assert err.value.code == "not_yours"
    assert svc.mine("someone", "dept_member") == [] and len(svc.mine("mint", "dept_member")) == 1 and len(svc.mine("kim", "it_admin")) == 1


def test_a_normal_visit_goes_through_the_statuses_and_a_step_tick_is_kept(svc):
    out = svc.sync("wo-a1", "mint", "dept_member", [op(type="status", to="en_route"), op(type="status", to="on_site"), op(type="step_done", step_id="s1"),
                                                     op(type="note", text="the light is off"), op(type="photo", name="p1.jpg"), op(type="status", to="verifying")])
    assert out["applied"] == 6 and out["refused"] == [] and out["wo"]["status"] == "verifying" and out["done"] == ["s1"] and out["wo"]["report"]["photos"] == ["p1.jpg"] and out["rev"] == 2


def test_a_locked_step_needs_an_expert_first(svc):
    out = svc.sync("wo-a1", "mint", "dept_member", [op(type="step_done", step_id="s2")])
    assert out["applied"] == 0 and out["refused"][0]["why"] == "locked_step_needs_an_expert"
    assert svc.sync("wo-a1", "mint", "dept_member", [op(type="confirm_locked", step_id="s2")])["refused"][0]["why"] == "expert_only"
    assert svc.sync("wo-a1", "kim", "it_admin", [op(type="confirm_locked", step_id="s2")])["applied"] == 1
    assert svc.sync("wo-a1", "mint", "dept_member", [op(type="step_done", step_id="s2")])["done"] == ["s2"]


def test_stop_if_and_the_help_button_escalate(svc):
    out = svc.sync("wo-a1", "mint", "dept_member", [op(type="stop_if", step_id="s3")])
    assert out["wo"]["status"] == "escalated" and out["escalation"] == "stop_if at s3"
    assert svc.sync("wo-a1", "mint", "dept_member", [op(type="stop_if", step_id="s1")])["refused"][0]["why"] == "no_stop_condition"       # s1 has none


def test_a_phone_with_an_older_status_does_not_overwrite_the_server(svc):
    svc.sync("wo-a1", "kim", "it_admin", [op(type="status", to="en_route"), op(type="status", to="on_site"), op(type="status", to="escalated")])     # IT escalated meanwhile
    out = svc.sync("wo-a1", "mint", "dept_member", [op(type="status", to="verifying"), op(type="step_done", step_id="s1"), op(type="note", text="done my part")],
                   base_rev=1, base_status="on_site")
    assert out["wo"]["status"] == "escalated"
    assert out["refused"] == [{"index": 0, "type": "status", "why": "status_moved_on:escalated"}]
    assert out["applied"] == 2 and out["done"] == ["s1"] and "done my part" in out["wo"]["report"]["notes"]        # what only adds is kept


def test_the_same_offline_batch_sent_twice_changes_nothing_the_second_time(svc):
    batch = [op(type="step_done", step_id="s1"), op(type="photo", name="p.jpg"), op(type="status", to="en_route")]
    first = svc.sync("wo-a1", "mint", "dept_member", batch, base_status="open")
    second = svc.sync("wo-a1", "mint", "dept_member", batch, base_status="open")
    assert first["done"] == second["done"] == ["s1"] and second["wo"]["report"]["photos"] == ["p.jpg"] and second["wo"]["status"] == "en_route"


@pytest.mark.parametrize("bad,why", [
    (op(type="status", to="flying"), "bad_transition"), (op(type="status", to="done"), "bad_transition"), (op(type="step_done", step_id="s9"), "no_such_step"),
    (op(type="note", text=""), "bad_note"), (op(type="note", text="password: Sup3rSecretValue-9981-real"), "bad_note"), (op(type="photo", name="../x"), "bad_photo"),
    (op(type="feedback", step_id="s1", verdict="great"), "bad_feedback"), (op(type="launch"), "bad_op"), (op(), "bad_op")])
def test_a_wrong_action_is_refused_and_the_rest_still_apply(svc, bad, why):
    out = svc.sync("wo-a1", "mint", "dept_member", [bad, op(type="step_done", step_id="s1")])
    assert out["refused"][0]["why"] == why and out["done"] == ["s1"]


def test_feedback_goes_into_the_report_and_bad_batches_are_refused(svc):
    out = svc.sync("wo-a1", "mint", "dept_member", [op(type="feedback", step_id="s1", verdict="wrong", note="the light is on the back")])
    assert out["wo"]["report"]["step_feedback"] == [{"step_id": "s1", "verdict": "wrong", "note": "the light is on the back"}]
    for bad in (None, "x", [1], [{}] * 51):
        with pytest.raises(WorkOrderError):
            svc.sync("wo-a1", "mint", "dept_member", bad)
    with pytest.raises(WorkOrderError):
        svc.sync("wo-zz", "mint", "dept_member", [])
    with pytest.raises(WorkOrderError):
        svc.sync("wo-a1", "other", "dept_member", [])


def test_a_done_order_takes_no_more_steps_and_closing_needs_verifying_first(svc):
    svc.sync("wo-a1", "kim", "it_admin", [op(type="status", to="on_site")])
    assert svc.sync("wo-a1", "mint", "dept_member", [op(type="status", to="done")])["refused"][0]["why"] == "bad_transition"
    svc.sync("wo-a1", "mint", "dept_member", [op(type="status", to="verifying"), op(type="status", to="done")])
    assert svc.view("wo-a1", "mint", "dept_member")["wo"]["status"] == "done"
    assert svc.sync("wo-a1", "mint", "dept_member", [op(type="step_done", step_id="s1")])["refused"][0]["why"] == "order_is_closed"


def test_it_survives_a_restart_and_an_invalid_order_is_not_added(tmp_path, svc):
    again = WorkOrders(tmp_path / "wo.json")
    assert again.view("wo-a1", "mint", "dept_member")["rev"] == 1
    with pytest.raises(WorkOrderError):
        again.add({"wo_id": "x"}, "mint")
    with pytest.raises(WorkOrderError):
        again.add(svc.view("wo-a1", "kim", "it_admin")["wo"], "mint")              # the same id twice


def test_an_expert_can_confirm_every_locked_step_at_once_and_nobody_else_can(svc):                 # T-25 decision 2026-12-08
    assert svc.sync("wo-a1", "mint", "dept_member", [op(type="confirm_all_locked")])["refused"][0]["why"] == "expert_only"
    assert svc.sync("wo-a1", "mint", "dept_member", [op(type="step_done", step_id="s2")])["applied"] == 0
    assert svc.sync("wo-a1", "kim", "it_admin", [op(type="confirm_all_locked")])["applied"] == 1
    assert svc.sync("wo-a1", "mint", "dept_member", [op(type="step_done", step_id="s2")])["done"] == ["s2"]
