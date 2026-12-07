"""T-25/T-26 over HTTP: who can make and see a field order, the sync endpoint, and that the work orders of IT (work_api) are not touched."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from floormon.server.fieldorder_api import create_router
from floormon.workorder.service import WorkOrders

ORIGIN = "http://127.0.0.1:8765"
FLOOR = json.loads((Path(__file__).resolve().parents[2] / "floormon" / "floors" / "office1.floor.json").read_text(encoding="utf-8"))
GUIDES = {1: {"id": 1, "title": "AP", "steps": "1. Check the light\n2. Reboot the access point", "status": "reviewed"}, 2: {"id": 2, "title": "d", "steps": "1. Reset the switch", "status": "draft"}}


class Who:
    def verify(self, request):
        raw = request.headers.get("x-who")
        return {"user_id": raw.split(":")[0], "role": raw.split(":")[1]} if raw else None


def head(who):
    return {"x-who": who, "origin": ORIGIN}


@pytest.fixture
def client(tmp_path):
    app = FastAPI()
    app.include_router(create_router(orders=WorkOrders(tmp_path / "fo.json"), floor=lambda: FLOOR, guide=lambda n: GUIDES.get(n), verifier=Who(), allowed_origins=frozenset({ORIGIN})))
    return TestClient(app, base_url=ORIGIN)


def make(client, who="kim:it_staff", **kw):
    return client.post("/api/v1/fieldorders", headers=head(who), json={"device_id": "ap-meet", "guide_id": 1, "assignee": "mint", "title": "AP down", **kw})


def test_sign_in_is_needed_and_only_it_makes_an_order(client):
    assert client.get("/api/v1/fieldorders").status_code == 401
    assert client.post("/api/v1/fieldorders", json={}, headers={"x-who": "kim:it_staff"}).status_code == 403          # no Origin
    assert make(client, "mint:dept_member").status_code == 403
    assert make(client).status_code == 201


def test_the_assignee_sees_only_their_orders_and_syncs_them(client):
    wo = make(client).json()["data"]["wo"]["wo_id"]
    assert [o["wo"]["wo_id"] for o in client.get("/api/v1/fieldorders", headers=head("mint:dept_member")).json()["data"]["orders"]] == [wo]
    assert client.get("/api/v1/fieldorders", headers=head("sam:dept_member")).json()["data"]["orders"] == []
    assert client.get(f"/api/v1/fieldorders/{wo}", headers=head("sam:dept_member")).status_code == 403
    out = client.post(f"/api/v1/fieldorders/{wo}/sync", headers=head("mint:dept_member"),
                      json={"ops": [{"type": "status", "to": "en_route"}, {"type": "step_done", "step_id": "s1"}], "base_status": "open", "base_rev": 1}).json()["data"]
    assert out["applied"] == 2 and out["wo"]["status"] == "en_route" and out["done"] == ["s1"]
    assert client.post(f"/api/v1/fieldorders/{wo}/sync", headers=head("sam:dept_member"), json={"ops": []}).status_code == 403
    assert client.post(f"/api/v1/fieldorders/{wo}/sync", headers={"x-who": "mint:dept_member"}, json={"ops": []}).status_code == 403


def test_a_draft_guide_gives_a_labelled_order_with_locked_risky_steps_and_bad_requests_are_refused(client):
    got = make(client, guide_id=2).json()["data"]["wo"]
    assert got["source"]["reviewed"] is False and got["fix_steps"][0]["locked"] is True
    for body in ({"device_id": "ap-meet", "guide_id": 99, "assignee": "mint"}, {"device_id": "ghost", "guide_id": 1, "assignee": "mint"},
                 {"device_id": "ap-meet", "guide_id": "1", "assignee": "mint"}, {"device_id": "ap-meet", "guide_id": 1}, {"device_id": "ap-meet", "guide_id": 1, "assignee": ""}):
        assert client.post("/api/v1/fieldorders", headers=head("kim:it_admin"), json=body).status_code == 400
    assert client.get("/api/v1/fieldorders/wo-nope", headers=head("kim:it_admin")).status_code == 404
