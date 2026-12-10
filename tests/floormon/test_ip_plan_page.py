"""The IP plan: what a plan may say, how one device is judged against it, taking over the asset register's ranges, and who may save."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from floormon.devices import ip_plan
from floormon.devices.ip_plan import IpPlanBook, PlanError, checked, judge, problems
from floormon.server.ip_plan_api import create_router

ORIGIN = "http://127.0.0.1:8765"
NET = {"name": "office", "cidr": "192.168.1.0/24", "gw": "192.168.1.1", "vlan": "10"}


def rng(a, b, **more):
    return {"from": f"192.168.1.{a}", "to": f"192.168.1.{b}", **more}


PLAN = checked({"networks": [NET], "ranges": [
    rng(1, 19, mode="blocked"), rng(20, 49, types=["printer"], mode="reservation"), rng(50, 59, dept="accounting", mode="static", reserved=["192.168.1.50"]),
    rng(60, 69, room="line", mode="static"), rng(90, 99, types=["ot"], mode="static", action="ticket"), rng(100, 220, mode="dhcp"),
    rng(230, 239, device="boss-pc", manage="self")]})
PC = {"id": "pc", "name": "PC", "kind": "pc", "room": "", "dept": "", "ot": False}


def code(device, last, **taken):
    return judge(PLAN, {**PC, **device}, f"192.168.1.{last}")["code"]


@pytest.mark.parametrize("change, why", [
    ({"networks": [{"name": "a", "cidr": "8.8.8.0/24"}]}, "not_private"), ({"networks": [{"name": "a", "cidr": "192.168.1.5/24"}]}, "cidr_bad"),
    ({"networks": [NET, {"name": "b", "cidr": "192.168.1.128/25"}]}, "net_overlap"), ({"networks": [NET, NET]}, "name_twice"),
    ({"networks": [{**NET, "gw": "192.168.2.1"}]}, "gateway_outside"), ({"networks": [{**NET, "vlan": "5000"}]}, "vlan_bad"),
    ({"ranges": [rng(0, 10)]}, "range_edges"), ({"ranges": [rng(30, 20)]}, "range_backwards"), ({"ranges": [rng(10, 30), rng(30, 40)]}, "range_overlap"),
    ({"ranges": [{"from": "192.168.2.1", "to": "192.168.2.9"}]}, "range_outside"), ({"ranges": [rng(10, 20, reserved=["192.168.1.30"])]}, "reserved_bad"),
    ({"ranges": [rng(10, 20, types=["toaster"])]}, "bad_request"), ({"ranges": [rng(10, 20, dept="nobody")]}, "bad_request")])
def test_what_a_plan_may_not_say(change, why):
    with pytest.raises(PlanError) as caught:
        checked({"networks": [NET], "ranges": [], **change})
    assert caught.value.code == why


def test_the_more_specific_rule_wins_and_no_rule_means_nothing_to_say():
    assert code({"kind": "printer"}, 25) == "in_range" and code({"kind": "printer"}, 120) == "wrong_range"
    assert code({}, 120) == "no_rule" and code({}, 5) == "blocked" and code({"dept": "accounting"}, 50) == "reserved"
    assert code({}, 25) == "other_scope" and code({"kind": "printer", "dept": "accounting"}, 55) == "wrong_range"       # type beats department
    assert code({"dept": "accounting"}, 55) == "in_range" and code({"room": "line"}, 65) == "in_range" and code({"ot": True}, 95) == "in_range"
    assert code({"id": "boss-pc", "kind": "printer"}, 120) == "self"                                                    # the device rule beats the type rule
    assert judge(PLAN, PC, "10.0.0.5")["code"] == "outside_network" and judge({"networks": [], "ranges": []}, PC, "10.0.0.5")["code"] == "no_plan"


def test_the_suggestion_skips_what_is_taken_and_reserved_and_is_not_given_for_dhcp():
    verdict = judge(PLAN, {**PC, "dept": "accounting"}, "192.168.1.200", {"192.168.1.51"})
    assert verdict["suggest"] == "192.168.1.52" and verdict["expected"] == ["192.168.1.50-192.168.1.59"]
    assert judge(checked({"networks": [NET], "ranges": [rng(100, 110, types=["pc"], mode="dhcp")]}), PC, "192.168.1.200")["suggest"] == ""


def test_what_does_not_fit_is_listed_once_per_device_and_shared_addresses_too():
    rows = [{**PC, "id": "a", "name": "A", "ip": "192.168.1.5"}, {**PC, "id": "b", "name": "B", "ip": "192.168.1.5"},
            {**PC, "id": "p", "name": "P", "kind": "printer", "ip": "192.168.1.120"}, {**PC, "id": "o", "name": "O", "ip": "10.1.1.1"}]
    assert sorted((p["code"], p["devices"][0]) for p in problems(PLAN, rows)) == [
        ("duplicate", "A"), ("outside", "O"), ("reserved_used", "A"), ("reserved_used", "B"), ("wrong_range", "P")]


def test_the_asset_registers_ranges_are_taken_over_once_and_kept(tmp_path):
    old = [{"id": 1, "name": "office", "first": "192.168.1.10", "last": "192.168.1.99", "dept": "accounting", "kinds": ["pc", "printer"], "reserved": ["192.168.1.10"]},
           {"id": 2, "name": "big", "first": "10.0.0.200", "last": "10.0.1.50", "dept": "", "kinds": [], "reserved": []}]
    book = IpPlanBook(tmp_path / "ip_plan.json", old_ranges=lambda: old)
    got = book.get()
    assert got["moved_in"] and [n["cidr"] for n in got["networks"]] == ["10.0.0.0/23", "192.168.1.0/24"]
    assert got["ranges"][1]["types"] == ["pc", "printer"] and got["ranges"][1]["reserved"] == ["192.168.1.10"] and got["ranges"][1]["name"] == "office"
    again = IpPlanBook(tmp_path / "ip_plan.json", old_ranges=lambda: [])
    assert again.get()["ranges"] == got["ranges"]
    saved = again.save(got["rev"], {"networks": [], "ranges": []})
    assert saved["moved_in"] is False and IpPlanBook(tmp_path / "ip_plan.json", old_ranges=lambda: old).get()["ranges"] == []      # emptied on purpose stays empty


def test_two_people_cannot_save_over_each_other_and_a_damaged_file_is_not_replaced(tmp_path):
    book = IpPlanBook(tmp_path / "p.json")
    book.save(0, {"networks": [NET], "ranges": []})
    with pytest.raises(PlanError) as caught:
        book.save(0, {"networks": [], "ranges": []})
    assert caught.value.status == 409
    (tmp_path / "p.json").write_text("{", encoding="utf-8")
    with pytest.raises(PlanError):
        IpPlanBook(tmp_path / "p.json").save(0, {"networks": [], "ranges": []})
    assert (tmp_path / "p.json").read_text(encoding="utf-8") == "{"


def _client(role, user="u", grants=None, host="127.0.0.1", book=None):
    class Verifier:
        def verify(self, request):
            return {"user_id": user, "role": role} if role else None
    app = FastAPI()
    app.include_router(create_router(book=book or IpPlanBook(None), devices=lambda: [{**PC, "kind": "printer", "ip": "192.168.1.120"}], verifier=Verifier(),
                                     allowed_origins=frozenset({ORIGIN}), granted=None if grants is None else lambda: grants))
    return TestClient(app, base_url=ORIGIN, client=(host, 50000), headers={"origin": ORIGIN})


def test_it_looks_and_tries_but_only_the_owner_or_a_granted_account_saves():
    book, body = IpPlanBook(None), {"rev": 0, "networks": [NET], "ranges": [rng(20, 49, types=["printer"], mode="dhcp")]}
    for role, user in (("it_admin", "ann"), ("it_staff", "sam")):
        client = _client(role, user, grants={"bob": "boss"}, book=book)
        assert client.get("/api/v1/ip/plan").json()["data"]["can_edit"] is False and client.put("/api/v1/ip/plan", json=body).status_code == 403
        tried = client.post("/api/v1/ip/plan/try", json={**body, "device_id": "pc", "ip": "192.168.1.120"}).json()["data"]
        assert tried["code"] == "wrong_range" and tried["suggest"] == ""
    assert book.get()["rev"] == 0                                                          # trying saves nothing
    assert _client("it_staff", "bob", grants={"bob": "boss"}, book=book).put("/api/v1/ip/plan", json=body).status_code == 200
    assert _client("owner", book=book).get("/api/v1/ip/plan").json()["data"]["ranges"][0]["size"] == 30
    for client in (_client("dept_member"), _client(None), _client("owner", host="192.168.1.7")):
        assert client.get("/api/v1/ip/plan").status_code == 403
    bad = _client("owner", book=book).put("/api/v1/ip/plan", json={"rev": 1, "networks": [NET], "ranges": [rng(0, 5)]})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "range_edges"
    assert _client("owner", book=book).put("/api/v1/ip/plan", json={"rev": 1, "networks": [NET], "ranges": []}, headers={"origin": "http://evil"}).status_code == 403


def _old(first, last, **more):
    return {"id": 1, "name": "r", "first": first, "last": last, "dept": "", "kinds": [], "reserved": [], **more}


@pytest.mark.parametrize("ranges", [
    [_old("10.0.0.0", "10.0.0.255", reserved=["10.0.0.0", "10.0.0.9"])], [_old("192.168.0.0", "192.168.0.50")], [_old("192.168.1.0", "192.168.1.255")],
    [_old(f"10.0.{n}.1", f"10.0.{n}.9") for n in range(50)], [_old("10.1.0.10", "10.1.3.9")], [_old("172.16.0.255", "172.16.1.0")]])
def test_whatever_the_asset_register_accepted_can_be_taken_over(ranges):
    got = ip_plan.from_asset_ranges(ranges)
    assert len(got["ranges"]) == len(ranges)


def test_taking_over_does_not_widen_the_network_for_a_whole_24():
    assert [n["cidr"] for n in ip_plan.from_asset_ranges([_old("192.168.1.0", "192.168.1.255")])["networks"]] == ["192.168.1.0/24"]


def test_a_device_with_no_department_written_down_is_not_called_wrong_for_it():
    plan = checked({"networks": [NET], "ranges": [rng(20, 29, dept="accounting", types=["pc"])]})
    assert judge(plan, PC, "192.168.1.25")["ok"]
    assert [p["code"] for p in problems(plan, [{**PC, "dept": "sales", "ip": "192.168.1.25"}])] == ["wrong_dept"]
    room = checked({"networks": [NET], "ranges": [rng(20, 29, room="line")]})
    assert [p["code"] for p in problems(room, [{**PC, "room": "office", "ip": "192.168.1.25"}])] == ["wrong_room"]


def test_a_marked_control_device_goes_by_the_control_rule_not_by_being_a_pc():
    plan = checked({"networks": [NET], "ranges": [rng(90, 99, types=["ot"]), rng(100, 220, types=["pc"])]})
    assert judge(plan, {**PC, "ot": True}, "192.168.1.150")["code"] == "wrong_range" and judge(plan, PC, "192.168.1.150")["code"] == "in_range"
    only_pc = checked({"networks": [NET], "ranges": [rng(100, 220, types=["pc"])]})
    assert judge(only_pc, {**PC, "ot": True}, "192.168.1.150")["code"] == "in_range"


def test_the_asset_register_still_opens_when_the_plan_cannot_be_read(tmp_path):
    from floormon.assets.register import AssetBook, AssetError
    book = AssetBook(None, lambda: [])
    broken = IpPlanBook(tmp_path / "p.json")
    (tmp_path / "p.json").write_text("{", encoding="utf-8")
    book.ip_plan = lambda: (broken.get(), {})
    assert book.view()["plan"]["unreadable"] is True
    with pytest.raises(AssetError):
        book.suggest(1, lambda ip: "")


@pytest.mark.parametrize("address", ["10.0.0.0", "10.255.255.255", "192.168.0.0", "192.168.255.255", "172.16.0.0", "172.31.255.255"])
def test_an_old_range_of_one_unusable_address_does_not_stop_the_rest(address):
    got = ip_plan.from_asset_ranges([_old(address, address), _old("192.168.5.10", "192.168.5.20")])
    assert [r["from"] for r in got["ranges"]] == ["192.168.5.10"]


def test_no_department_written_down_keeps_a_pc_where_it_is_even_when_other_rules_fit_it():
    plan = checked({"networks": [NET], "ranges": [rng(20, 29, dept="accounting", types=["pc"]), rng(100, 220, types=["pc"])]})
    assert judge(plan, PC, "192.168.1.25")["ok"]
    assert judge(plan, {**PC, "dept": "sales"}, "192.168.1.25")["code"] == "wrong_range"
    assert judge(plan, {**PC, "kind": "printer"}, "192.168.1.25")["code"] == "other_scope"


def test_only_the_owner_switches_the_warnings_and_the_page_shows_what_would_be_told():
    from floormon.devices.ip_watch import IpWatch
    book = IpPlanBook(None)
    devices = lambda: [{**PC, "kind": "printer", "ip": "192.168.1.120"}]
    watch = IpWatch(None, book.get, devices)

    def client(role, user="u", origin=ORIGIN):
        class Verifier:
            def verify(self, request):
                return {"user_id": user, "role": role}
        app = FastAPI()
        app.include_router(create_router(book=book, devices=devices, verifier=Verifier(), allowed_origins=frozenset({ORIGIN}),
                                         granted=lambda: {"bob": "boss"}, watch=watch, can_tell=lambda: False))
        return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000), headers={"origin": origin})

    url = "/api/v1/ip/plan/alerts"
    assert client("owner").put(url, json={"on": True}).json()["error"]["code"] == "no_plan"
    book.save(0, {"networks": [NET], "ranges": [rng(20, 49, types=["printer"])]})
    for who in (client("it_admin"), client("it_staff", "bob"), client("owner", origin="http://evil")):
        assert who.put(url, json={"on": True}).status_code == 403
    assert client("owner").put(url, json={"on": "yes"}).status_code == 400 and watch.status()["on"] is False
    shown = client("owner").put(url, json={"on": True}).json()["data"]["alerts"]
    assert shown["on"] is True and shown["can_switch"] is True and shown["channel"] is False and [p["code"] for p in shown["problems"]] == ["wrong_range"]
    assert client("it_admin").get("/api/v1/ip/plan").json()["data"]["alerts"]["can_switch"] is False
    assert client("owner").put(url, json={"on": False}).json()["data"]["alerts"]["on"] is False


def test_an_unknown_department_does_not_beat_a_rule_for_the_device_or_its_type():
    plan = checked({"networks": [NET], "ranges": [rng(20, 29, dept="accounting"), rng(50, 59, device="pc"), rng(100, 120, types=["printer"])]})
    assert judge(plan, PC, "192.168.1.25")["code"] == "wrong_range"
    assert judge(plan, {**PC, "id": "x", "kind": "printer"}, "192.168.1.25")["code"] == "wrong_range"
    assert judge(plan, {**PC, "id": "x"}, "192.168.1.25")["ok"]
