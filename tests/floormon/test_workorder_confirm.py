"""T-25 follow-up (2026-12-11): confirming every locked step of a field order over HTTP is for experts only and leaves a trace of who did it;
the impact of switching a device off is not overstated on a map with a loop that has no source."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from floormon.server.fieldorder_api import create_router
from floormon.workorder import impact
from floormon.workorder.service import WorkOrders

ORIGIN = "http://127.0.0.1:8765"
FLOOR = json.loads((Path(__file__).resolve().parents[2] / "floormon" / "floors" / "office1.floor.json").read_text(encoding="utf-8"))
DRAFT_GUIDE = {"id": 2, "title": "d", "steps": "1. Reset the switch\n2. Reboot the access point\n3. Look at the light", "status": "draft"}   # a draft: risky steps lock


class Who:
    def verify(self, request):
        raw = request.headers.get("x-who")
        return {"user_id": raw.split(":")[0], "role": raw.split(":")[1]} if raw else None


class Trail:
    def __init__(self) -> None:
        self.rows: list[tuple] = []

    def record(self, actor, action, target="", **detail):
        self.rows.append((actor, action, target, detail))
        return True


def head(who):
    return {"x-who": who, "origin": ORIGIN}


@pytest.fixture
def api(tmp_path):
    app = FastAPI()
    app.state.audit = Trail()
    app.include_router(create_router(orders=WorkOrders(tmp_path / "fo.json"), floor=lambda: FLOOR, guide=lambda n: DRAFT_GUIDE if n == 2 else None,
                                     verifier=Who(), allowed_origins=frozenset({ORIGIN})))
    client = TestClient(app, base_url=ORIGIN)
    wo = client.post("/api/v1/fieldorders", headers=head("kim:it_admin"), json={"device_id": "ap-meet", "guide_id": 2, "assignee": "mint", "title": "AP down"}).json()["data"]["wo"]
    return client, app.state.audit, wo


def sync(client, wo_id, who, ops):
    return client.post(f"/api/v1/fieldorders/{wo_id}/sync", headers=head(who), json={"ops": ops})


# ── 2: nobody but an expert confirms, also when the request is made straight to the API ─────────────

def test_the_assignee_cannot_confirm_the_locked_steps_by_calling_the_api_directly(api):
    client, trail, wo = api
    locked = [s["step_id"] for s in wo["fix_steps"] if s.get("locked")]
    assert locked
    for ops in ([{"type": "confirm_all_locked"}], [{"type": "confirm_locked", "step_id": locked[0]}]):
        out = sync(client, wo["wo_id"], "mint:dept_member", ops).json()["data"]
        assert out["applied"] == 0 and out["refused"][0]["why"] == "expert_only" and out["confirmed"] == []
    for role in ("it_staff", "dept_member"):                                    # IT staff are not experts either
        assert sync(client, wo["wo_id"], f"mint:{role}", [{"type": "confirm_all_locked"}]).json()["data"]["confirmed"] == []
    assert not [r for r in trail.rows if r[1] == "fieldorder_locked_confirmed"]


def test_an_expert_confirms_all_locked_steps_and_the_assignee_can_then_tick_them(api):
    client, _, wo = api
    locked = [s["step_id"] for s in wo["fix_steps"] if s.get("locked")]
    out = sync(client, wo["wo_id"], "kim:it_admin", [{"type": "confirm_all_locked"}]).json()["data"]
    assert out["applied"] == 1 and sorted(out["confirmed"]) == sorted(locked)
    tick = sync(client, wo["wo_id"], "mint:dept_member", [{"type": "step_done", "step_id": locked[0]}]).json()["data"]
    assert tick["done"] == [locked[0]]


# ── 4: the audit log says who confirmed and how many steps ──────────────────────────────────────────

def test_a_confirmation_is_in_the_audit_log_with_the_person_and_the_steps(api):
    client, trail, wo = api
    locked = [s["step_id"] for s in wo["fix_steps"] if s.get("locked")]
    sync(client, wo["wo_id"], "kim:it_admin", [{"type": "confirm_all_locked"}])
    rows = [r for r in trail.rows if r[1] == "fieldorder_locked_confirmed"]
    assert len(rows) == 1
    actor, _, target, detail = rows[0]
    assert actor == "kim" and target == wo["wo_id"] and detail["count"] == len(locked) and detail["steps"] == sorted(locked)


def test_confirming_again_adds_no_second_audit_row_and_a_batch_without_confirming_adds_none(api):
    client, trail, wo = api
    sync(client, wo["wo_id"], "kim:it_admin", [{"type": "confirm_all_locked"}])
    sync(client, wo["wo_id"], "kim:it_admin", [{"type": "confirm_all_locked"}])                 # nothing new to confirm
    sync(client, wo["wo_id"], "mint:dept_member", [{"type": "status", "to": "en_route"}])
    assert len([r for r in trail.rows if r[1] == "fieldorder_locked_confirmed"]) == 1


def test_a_single_step_confirmation_is_audited_too(api):
    client, trail, wo = api
    first = next(s["step_id"] for s in wo["fix_steps"] if s.get("locked"))
    sync(client, wo["wo_id"], "kim:it_admin", [{"type": "confirm_locked", "step_id": first}])
    rows = [r for r in trail.rows if r[1] == "fieldorder_locked_confirmed"]
    assert len(rows) == 1 and rows[0][3]["steps"] == [first] and rows[0][3]["count"] == 1


# ── 3: a loop nothing feeds is not counted as cut ───────────────────────────────────────────────────

def test_a_loop_with_no_source_is_not_reported_as_cut():
    loop = [{"from": "a", "to": "b"}, {"from": "b", "to": "c"}, {"from": "c", "to": "a"}]
    assert impact(loop, "a") == [] and impact(loop, "b") == []          # no source: we cannot know what depends on what, so we do not claim a cut


def test_a_fed_island_beside_a_sourceless_loop_still_counts_and_the_loop_does_not_leak_in():
    links = [{"from": "core", "to": "sw"}, {"from": "sw", "to": "ap"},                  # fed island: core -> sw -> ap
             {"from": "x", "to": "y"}, {"from": "y", "to": "x"}, {"from": "y", "to": "z"}]   # loop x<->y feeding z, nothing feeds the loop
    assert impact(links, "sw") == ["ap"]
    assert impact(links, "x") == [] and impact(links, "y") == []


def test_a_loop_hanging_off_a_source_is_cut_when_its_only_way_in_goes_off():
    links = [{"from": "core", "to": "a"}, {"from": "a", "to": "b"}, {"from": "b", "to": "c"}, {"from": "c", "to": "b"}]
    assert impact(links, "a") == ["b", "c"]                                             # b and c are only reachable through a
    assert impact(links, "core") == ["a", "b", "c"]
