"""T-27: the QR holds only an address; the page behind it needs a sign-in and IT role; wrong/missing step feedback lands in the case log of the device."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from floormon.kb.book import KnowledgeBook
from floormon.server.fieldorder_api import create_router
from floormon.workorder import qr
from floormon.workorder.service import WorkOrders

ORIGIN = "http://127.0.0.1:8765"
FLOOR = json.loads((Path(__file__).resolve().parents[2] / "floormon" / "floors" / "office1.floor.json").read_text(encoding="utf-8"))


class Who:
    def verify(self, request):
        raw = request.headers.get("x-who")
        return {"user_id": raw.split(":")[0], "role": raw.split(":")[1]} if raw else None


def head(who):
    return {"x-who": who, "origin": ORIGIN}


def test_the_address_is_checked_and_the_svg_is_made():
    assert qr.device_url("http://192.168.1.5:8765/", "ap-meet") == "http://192.168.1.5:8765/d/ap-meet"
    for bad in ("../x", "a b", "", "x" * 65, None, 5, "a/b"):
        with pytest.raises(qr.QrError):
            qr.device_path(bad)
    for base in ("javascript:alert(1)", "http://user@h", "http://h/path", "http://h?x=1", "ftp://h", ""):
        with pytest.raises(qr.QrError):
            qr.device_url(base, "ap-meet")
    out = qr.svg("http://127.0.0.1:8765/d/ap-meet")
    assert out.startswith("<svg") and "<script" not in out


@pytest.fixture
def env(tmp_path):
    book = KnowledgeBook(tmp_path / "kb.json", clock=lambda: datetime(2026, 12, 8, tzinfo=timezone.utc))
    n = book.save_guide("kim", {"title": "AP", "keywords": "ap", "symptoms": "", "steps": "1. Check the light\n2. Reboot the access point", "staff_message": ""})
    book.review("kim", n, book._guide(n)["edited_at"])
    book.add_case("kim", {"status": "done", "ticket_id": 9, "title": "AP down", "device_id": "ap-meet", "priority": "high"}, "Replaced the cable", n)

    def feedback(entry):
        tail = entry["playbook_id"].removeprefix("guide-")
        book.add_step_feedback(entry["by"], wo_id=entry["wo_id"], case_id=entry["case_id"], guide_id=int(tail), device_id=entry["device_id"],
                               step_id=entry["step_id"], verdict=entry["verdict"], note=entry["note"])

    orders = WorkOrders(tmp_path / "fo.json", on_feedback=feedback)
    app = FastAPI()
    app.include_router(create_router(orders=orders, floor=lambda: FLOOR, guide=lambda i: {**book._guide(i), "id": i}, verifier=Who(),
                                     allowed_origins=frozenset({ORIGIN}), history=book.device_history))
    client = TestClient(app, base_url=ORIGIN)
    made = client.post("/api/v1/fieldorders", headers=head("kim:it_admin"), json={"device_id": "ap-meet", "guide_id": n, "assignee": "mint", "case_id": "T-9", "title": "AP down"})
    assert made.status_code == 201
    return client, book, made.json()["data"]["wo"]["wo_id"], n


def test_the_scan_address_shows_nothing_and_the_pages_need_sign_in_and_it_role(env):
    client, *_ = env
    hop = client.get("/d/ap-meet", follow_redirects=False)
    assert hop.status_code == 302 and hop.headers["location"] == "/viewer/app.html#d=ap-meet" and hop.text == ""
    assert client.get("/d/a b", follow_redirects=False).status_code == 404
    for path in ("/api/v1/devices/ap-meet/page", "/api/v1/devices/ap-meet/qr.svg"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=head("mint:dept_member")).status_code == 403
        assert client.get(path, headers=head("kim:it_staff")).status_code == 200
    assert client.get("/api/v1/devices/ghost/page", headers=head("kim:it_staff")).status_code == 404


def test_the_qr_points_at_the_device_and_only_at_an_allowed_address(env):
    client, *_ = env
    ok = client.get("/api/v1/devices/ap-meet/qr.svg", headers=head("kim:it_staff"))
    assert ok.headers["content-type"].startswith("image/svg+xml") and ok.text.startswith("<svg") and ok.headers["cache-control"] == "no-store"
    assert client.get("/api/v1/devices/ap-meet/qr.svg?base=http://evil.example", headers=head("kim:it_staff")).status_code == 400
    assert client.get("/api/v1/devices/ap-meet/qr.svg?base=" + ORIGIN, headers=head("kim:it_staff")).status_code == 200


def test_the_device_page_has_orders_history_and_the_guides_that_fixed_it_before(env):
    client, _, wo, n = env
    page = client.get("/api/v1/devices/ap-meet/page", headers=head("kim:it_staff")).json()["data"]
    assert page["device"]["id"] == "ap-meet" and page["cases"][0]["resolution"] == "Replaced the cable" and page["guides"] == [{"id": n, "title": "AP"}]
    assert [o["wo_id"] for o in page["orders"]] == [wo]                                 # IT roles see every order of the device


def test_wrong_or_missing_feedback_goes_to_the_case_log_of_that_device_once(env):
    client, book, wo, n = env
    ops = [{"type": "feedback", "step_id": "s1", "verdict": "wrong", "note": "the light is at the back; password: Sup3rSecretValue-9981-real"},
           {"type": "feedback", "step_id": "s2", "verdict": "ok", "note": ""}, {"type": "feedback", "step_id": "s2", "verdict": "missing", "note": "no step to check the port"}]
    for _ in range(2):                                                                  # the same offline batch sent twice
        assert client.post(f"/api/v1/fieldorders/{wo}/sync", headers=head("mint:it_staff"), json={"ops": ops}).status_code == 200
    got = book.device_history("ap-meet")["feedback"]
    assert len(got) == 2 and {f["verdict"] for f in got} == {"wrong", "missing"}
    assert all(f["case_id"] == "T-9" and f["guide_id"] == n and f["wo_id"] == wo and f["by"] == "mint" for f in got)
    assert "Sup3rSecretValue" not in json.dumps(got)
    assert book.device_history("other-device")["feedback"] == []


def test_a_failing_case_log_does_not_lose_the_work_order(tmp_path):
    def boom(entry):
        raise RuntimeError("disk full")

    orders = WorkOrders(None, on_feedback=boom)
    from floormon.workorder import generate
    wo = generate({"id": "T", "title": "t", "device_id": "ap-meet"}, FLOOR, playbook={"id": "guide-1", "steps": "1. Look", "reviewed": True}, new_id=lambda: "z")
    orders.add(wo, "mint")
    out = orders.sync("wo-z", "mint", "it_staff", [{"type": "feedback", "step_id": "s1", "verdict": "wrong", "note": "x"}])
    assert out["applied"] == 1 and out["wo"]["report"]["step_feedback"][0]["verdict"] == "wrong"


def test_the_knowledge_book_keeps_feedback_across_a_restart(tmp_path):
    book = KnowledgeBook(tmp_path / "k.json")
    book.add_step_feedback("a", wo_id="wo-1", case_id="T", guide_id=1, device_id="d1", step_id="s1", verdict="wrong", note="n")
    assert KnowledgeBook(tmp_path / "k.json").device_history("d1")["feedback"][0]["note"] == "n"
    with pytest.raises(Exception):
        book.add_step_feedback("a", wo_id="w", case_id="T", guide_id=1, device_id="d1", step_id="s1", verdict="ok", note="")


def test_a_scan_without_sign_in_reaches_the_viewer_and_no_data_with_the_whole_app_gate():
    """The app-wide gate lets /d/<id> through only because it answers with a redirect; the pages with data stay behind it."""
    from floormon.server.auth_api import PUBLIC, PUBLIC_PREFIXES
    assert "/d/" in PUBLIC_PREFIXES
    assert not any(("fieldorders" in p or "/devices/" in p) for p in PUBLIC) and not any(("fieldorders" in x or "devices" in x) for x in PUBLIC_PREFIXES)


def test_every_view_section_of_the_viewer_has_its_own_id():
    import re
    html = (Path(__file__).resolve().parents[2] / "floormon" / "viewer" / "app.html").read_text(encoding="utf-8")
    ids = re.findall(r'<section class="view" id="([^"]+)"', html)
    assert len(ids) == len(set(ids)), sorted({i for i in ids if ids.count(i) > 1})
