"""
tests/floormon/test_assets.py
-----------------------------
The asset register, address ranges, free address suggestions and spreadsheets.
Floor plans and the network are stand-ins: nothing is asked or changed.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_assets.py -q
"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import AccountService
from floormon.assets import plan
from floormon.assets.plan import AssetError
from floormon.assets.register import AssetBook, flags
from floormon.server import auth
from floormon.server.app import create_app
from floormon.server.run import _LabStore

ORIGIN = "http://127.0.0.1:8765"
NOW = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "keys-dir"))
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


def device(device_id, kind="pc", ip="", room="บัญชี", source="user"):
    return {"id": device_id, "name": device_id.upper(), "kind": kind, "ip": ip, "room": room, "source": source}


FLOOR = [device("pc-1", ip="192.168.1.10"), device("prn-1", "printer", "192.168.1.50"),
         device("lab-1", ip="10.9.9.9", source="lab")]


def make(path=None, rows=FLOOR):
    return AssetBook(path, lambda: list(rows), clock=lambda: NOW)


def refused(call, *args) -> str:
    with pytest.raises(AssetError) as caught:
        call(*args)
    return caught.value.code


def a_range(**more):
    return {"name": "สำนักงาน", "addresses": "192.168.1.0/24", **more}


# ── ranges ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text, first, last", [
    ("192.168.1.0/24", "192.168.1.1", "192.168.1.254"), ("10.0.0.5-10.0.0.9", "10.0.0.5", "10.0.0.9"),
    (" 172.16.0.1 - 172.16.0.1 ", "172.16.0.1", "172.16.0.1"), ("192.168.1.8/31", "192.168.1.8", "192.168.1.9"),
    ("10.5.0.0/16", "10.5.0.1", "10.5.255.254")])
def test_ranges_that_are_read(text, first, last):
    assert tuple(map(str, plan.span(text))) == (first, last)


@pytest.mark.parametrize("text, code", [
    ("", "bad_range"), (None, "bad_range"), ("192.168.1.0", "bad_range"), ("192.168.1.5/24", "bad_range"),
    ("192.168.1.9-192.168.1.5", "bad_range"), ("a-b", "bad_address"), ("1-2-3", "bad_range"),
    ("10.0.0.0/8", "bad_range"), ("8.8.8.0/24", "not_private"), ("192.168.255.250-192.169.0.5", "not_private"),
    ("127.0.0.1-127.0.0.9", "not_private"), ("169.254.0.0/24", "not_private"), ("fe80::/64", "bad_range"),
    ("x" * 41, "bad_range")])
def test_ranges_that_are_refused(text, code):
    assert refused(plan.span, text) == code


@pytest.mark.parametrize("fields, code", [
    (None, "bad_request"), (a_range(name=""), "name_required"), (a_range(dept="x"), "bad_request"),
    (a_range(kinds="pc"), "bad_request"), (a_range(kinds=["toaster"]), "bad_request"),
    (a_range(reserved="192.168.1.1"), "bad_request"), (a_range(reserved=[1]), "bad_reserved"),
    (a_range(reserved=["nope"]), "bad_address"), (a_range(reserved=["192.168.2.1"]), "bad_reserved")])
def test_range_fields(fields, code):
    assert refused(make().add_range, fields) == code


@pytest.mark.parametrize("other", ["192.168.1.0/24", "192.168.1.254-192.168.2.9", "192.168.0.200-192.168.1.1",
                                   "192.168.1.20-192.168.1.30", "192.168.0.0/22"])
def test_ranges_do_not_overlap(other):
    book = make()
    book.add_range(a_range())
    assert refused(book.add_range, a_range(addresses=other)) == "overlaps"


def test_neighbouring_ranges_are_fine_and_sorted():
    book = make()
    book.add_range(a_range(addresses="192.168.10.0/24"))
    book.add_range(a_range(addresses="192.168.2.0/24"))
    assert [r["first"] for r in book.view()["plan"]["ranges"]] == ["192.168.2.1", "192.168.10.1"]


def codes(found):
    return sorted((p["code"], p["ip"]) for p in found["problems"])


def test_what_does_not_fit():
    rows = [device("pc-1", ip="192.168.1.10"), device("pc-2", ip="192.168.1.10"),
            device("prn-1", "printer", "192.168.1.1"), device("pc-3", ip="192.168.9.9"),
            device("pc-4", ip="not an address")]
    ranges = [{"name": "r", "first": "192.168.1.1", "last": "192.168.1.100", "dept": "", "kinds": ["pc"],
               "reserved": ["192.168.1.1", "192.168.1.2"]}]
    found = plan.check(ranges, rows)
    assert codes(found) == [("duplicate", "192.168.1.10"), ("outside", "192.168.9.9"),
                            ("reserved_used", "192.168.1.1"), ("wrong_kind", "192.168.1.1")]
    row = found["ranges"][0]
    assert (row["size"], row["used"], row["free"]) == (100, 2, 100 - 3)
    assert codes(plan.check([], rows)) == [("duplicate", "192.168.1.10")]      # no plan, no guesses


def test_the_wrong_department():
    book = make()
    book.add_range(a_range(dept="sales"))
    assert codes(book.view()["plan"]) == []                # nobody said whose they are
    book.save("pc-1", {"dept": "accounting"})
    assert codes(book.view()["plan"]) == [("wrong_dept", "192.168.1.10")]


# ── a free address ──────────────────────────────────────────────────────────

RANGE = {"first": "192.168.1.1", "last": "192.168.1.60", "reserved": ["192.168.1.1"]}


def test_the_first_address_nobody_uses_or_answers():
    used = [device("a", ip="192.168.1.2")]
    asked = []

    def ask(ip):
        asked.append(ip)
        return "AA-BB" if ip == "192.168.1.3" else ""

    assert plan.suggest(RANGE, used, ask) == {"ip": "192.168.1.4", "checked": True, "answered": 1}
    assert asked == ["192.168.1.3", "192.168.1.4"]


def test_when_this_computer_cannot_ask():
    assert plan.suggest(RANGE, [], lambda ip: None) == {"ip": "192.168.1.2", "checked": False, "answered": 0}


def test_giving_up():
    calls = []
    assert refused(plan.suggest, RANGE, [], lambda ip: calls.append(ip) or "X") == "all_answer"
    assert len(calls) == plan.ASKED_MAX
    full = {"first": "192.168.1.1", "last": "192.168.1.2", "reserved": ["192.168.1.1"]}
    assert refused(plan.suggest, full, [device("a", ip="192.168.1.2")], lambda ip: "") == "range_full"


# ── the register ────────────────────────────────────────────────────────────

def test_floor_devices_are_there_and_lab_ones_are_not():
    rows = make().view()["assets"]
    assert [r["key"] for r in rows] == ["pc-1", "prn-1"]
    assert rows[0]["ip"] == "192.168.1.10" and rows[0]["on_plan"]


def test_facts_added_to_a_floor_device_keep_the_plan_in_charge():
    book = make()
    book.save("pc-1", {"owner": "สมชาย", "name": "renamed", "kind": "server", "serial": " S1 "})
    row = next(r for r in book.assets() if r["key"] == "pc-1")
    assert (row["owner"], row["serial"], row["name"], row["kind"]) == ("สมชาย", "S1", "PC-1", "pc")
    assert refused(book.remove, "pc-1") == "on_plan"


def test_a_device_that_left_the_plan_is_kept_until_removed():
    rows = list(FLOOR)
    book = make(rows=rows)
    book.save("pc-1", {"serial": "S1"})
    rows.remove(rows[0])
    book._rows = lambda: rows
    row = next(r for r in book.assets() if r["key"] == "pc-1")
    assert row["missing"] and row["serial"] == "S1"
    book.remove("pc-1")
    assert all(r["key"] != "pc-1" for r in book.assets())


def test_things_that_are_not_on_a_plan():
    book = make()
    key = book.save("", {"name": "UPS ห้องเซิร์ฟเวอร์", "kind": "ups"})
    assert key == "#1" and book.save(key, {"note": "แบตเปลี่ยนแล้ว"}) == key
    assert refused(book.save, key, {"name": ""}) == "name_required"
    assert refused(book.save, "", {"kind": "ups"}) == "name_required"
    assert refused(book.save, "#9", {"note": "x"}) == "not_found"
    assert refused(book.save, "ghost", {"note": "x"}) == "not_found"
    assert book.remove(key) == "UPS ห้องเซิร์ฟเวอร์" and refused(book.remove, key) == "not_found"


@pytest.mark.parametrize("fields, code", [
    (None, "bad_request"), ({"owner": 5}, "bad_request"), ({"owner": "x" * 61}, "too_long"),
    ({"dept": "x"}, "bad_dept"), ({"warranty_until": "12/01/2027"}, "bad_date"),
    ({"last_update": "2026-13-01"}, "bad_date")])
def test_bad_facts(fields, code):
    assert refused(make().save, "pc-1", fields) == code


@pytest.mark.parametrize("row, found", [
    ({"kind": "printer"}, []), ({"kind": "pc"}, ["update_unknown"]),
    ({"kind": "pc", "last_update": "2026-11-01"}, []), ({"kind": "server", "last_update": "2026-09-01"}, ["update_old"]),
    ({"warranty_until": "2026-11-30"}, ["warranty_ended"]), ({"warranty_until": "2026-12-01"}, ["warranty_soon"]),
    ({"warranty_until": "2027-01-30"}, ["warranty_soon"]), ({"warranty_until": "2027-01-31"}, [])])
def test_flags(row, found):
    assert flags(row, NOW.date()) == found


def test_kept_and_damaged(tmp_path):
    path = tmp_path / "a" / "assets.json"
    book = make(path)
    book.save("pc-1", {"owner": "ก"})
    book.save("", {"name": "UPS"})
    book.add_range(a_range(reserved=["192.168.1.1"]))
    again = make(path)
    assert again.view() == book.view()
    assert again.save("", {"name": "second"}) == "#3"
    for content in ("no", "[]", '{"devices": [], "others": [], "ranges": [], "next": 1}',
                    '{"devices": {}, "others": [], "ranges": [{"id": 1, "name": "x", "first": "8.8.8.8", "last": "8.8.8.9"}], "next": 2}'):
        path.write_text(content)
        assert [r["key"] for r in make(path).assets()] == ["pc-1", "prn-1"]
        assert path.with_name("assets.json.unreadable").read_text() == content


def test_what_cannot_be_saved_does_not_change(tmp_path):
    (tmp_path / "file").write_text("x")
    book = make(tmp_path / "file" / "assets.json")
    assert refused(book.save, "pc-1", {"owner": "ก"}) == "cannot_save"
    assert all(not r["owner"] for r in book.assets())


# ── spreadsheets ────────────────────────────────────────────────────────────

SHEET = ("device_id,name,kind,serial,owner,warranty_until\n"
         "pc-1,ignored,ignored,S1,สมชาย,2027-01-01\n"
         ",UPS,ups,U1,,\n"
         ",\"จอ, สำรอง\",monitor,,ฝ่ายขาย,\n")


def test_looking_first_changes_nothing():
    book = make()
    found = book.import_csv(SHEET, False)
    assert (found["added"], found["changed"], found["error_count"], found["applied"]) == (2, 1, 0, False)
    assert len(book.assets()) == 2 and all(not r["serial"] for r in book.assets())


def test_importing_then_again():
    book = make()
    book.import_csv("﻿" + SHEET, True)
    rows = {r["name"]: r for r in book.assets()}
    assert rows["PC-1"]["serial"] == "S1" and rows["PC-1"]["kind"] == "pc" and rows["จอ, สำรอง"]["owner"] == "ฝ่ายขาย"
    found = book.import_csv("serial,note,name\nU1,เปลี่ยนแบต,\n", True)
    assert (found["added"], found["changed"]) == (0, 1)
    rows = {r["name"]: r for r in book.assets()}
    assert rows["UPS"]["note"] == "เปลี่ยนแบต" and rows["UPS"]["kind"] == "ups"        # blanks keep


def test_one_bad_row_stops_everything():
    book = make()
    text = "name,dept,device_id\nok,it,\nbad,nowhere,\n,,\n,it,\nx,,ghost\n"
    found = book.import_csv(text, False)
    assert [(e["line"], e["code"]) for e in found["errors"]] == [
        (3, "bad_dept"), (4, "name_required"), (5, "unknown_device")]
    assert refused(book.import_csv, text, True) == "has_errors"
    assert len(book.assets()) == 2


@pytest.mark.parametrize("text, code", [
    ("", "empty_file"), (None, "empty_file"), ("a,b\n1,2\n", "bad_columns"), ("name,password\nx,y\n", "bad_columns"),
    ("owner\nx\n", "bad_columns"), ("name\n" + "x\n" * 1001, "too_many_rows"),
    ("name\n" + "x" * 210000, "file_too_large")])
def test_sheets_that_are_refused(text, code):
    assert refused(make().import_csv, text, True) == code


def test_a_download_cannot_run_as_a_formula_and_comes_back_the_same():
    book = make()
    for name in ('=HYPERLINK("http://evil","x")', "+1+1", "-2", "@SUM(A1)"):
        book.save("", {"name": name, "owner": "=cmd", "note": name})
    text = book.export_csv()
    assert text.startswith("﻿device_id,name")
    cells = [c for line in csv.reader(io.StringIO(text.lstrip("﻿"))) for c in line]
    assert not [c for c in cells if c.startswith(("=", "+", "-", "@"))]
    other = make()
    other.import_csv(text, True)
    assert {r["name"] for r in other.assets()} >= {"+1+1", "-2", "@SUM(A1)"}
    assert any(r["owner"] == "=cmd" for r in other.assets())


# ── routes ──────────────────────────────────────────────────────────────────

class Site:
    def __init__(self, tmp_path=None):
        self.accounts = AccountService(MemoryRepo())
        boss = self.accounts.create_first_owner("boss", "Boss", "owner-test-pass-71")
        for name, role in (("sam", "it_staff"), ("mint", "dept_member")):
            self.accounts.create_user(boss, username=name, name=name.title(), role=role, dept="it",
                                      password="staff-test-pass-54")
            self.accounts.repo.update_user(name, must_change=False)
        self.store = _LabStore()
        self.app = create_app(store=self.store, floor_data={"rooms": [], "devices": [], "links": []},
                              accounts=self.accounts, monitoring=True, public_base_url=ORIGIN,
                              allowed_origins=frozenset({ORIGIN}),
                              assets_file=tmp_path / "assets.json" if tmp_path else None)
        self.book = self.app.state.assets
        self.book._rows = lambda: list(FLOOR)
        self.asked = []
        self.app.state.addresses._resolve = lambda ip: self.asked.append(ip) or ""

    def signed(self, name):
        client = TestClient(self.app, base_url=ORIGIN, client=("127.0.0.1", 50000), headers={"origin": ORIGIN})
        password = "owner-test-pass-71" if name == "boss" else "staff-test-pass-54"
        assert client.post("/api/v1/auth/login",
                           json={"username": name, "password": password}).status_code == 200
        return client


PATH = "/api/v1/assets"


def error(reply):
    return reply.json()["error"]["code"]


def data(reply):
    assert reply.status_code in (200, 201), reply.text
    return reply.json()["data"]


def test_the_whole_way():
    site = Site()
    boss, sam = site.signed("boss"), site.signed("sam")
    first = data(sam.get(PATH))
    assert [a["key"] for a in first["assets"]] == ["pc-1", "prn-1"] and first["can_manage"] is False
    saved = data(sam.post(PATH, json={"key": "pc-1", "fields": {"owner": "OWNER-CANARY"}}))
    assert saved["saved"] == "pc-1"
    for reply in (sam.post(f"{PATH}/ranges", json=a_range()), sam.post(f"{PATH}/remove", json={"key": "x"}),
                  sam.post(f"{PATH}/import", json={"csv": SHEET}), sam.get(f"{PATH}/export.csv")):
        assert error(reply) == "not_an_approver"
    # With the IP plan page the ranges are written there only; the register shows how full they are and suggests from them.
    assert error(boss.post(f"{PATH}/ranges", json=a_range())) == "use_ip_plan"
    data(boss.put("/api/v1/ip/plan", json={"rev": 0, "networks": [{"name": "office", "cidr": "192.168.1.0/24"}], "ranges": [{"from": "192.168.1.1", "to": "192.168.1.254"}]}))
    shown = data(boss.get(PATH))["plan"]
    assert shown["from_ip_plan"] is True
    number = shown["ranges"][0]["id"]
    offer = data(sam.post(f"{PATH}/ranges/{number}/suggest", json={}))
    assert offer["ip"] == "192.168.1.1" and offer["checked"] and site.asked == ["192.168.1.1"]
    preview = data(boss.post(f"{PATH}/import", json={"csv": SHEET}))
    assert preview["imported"]["applied"] is False
    data(boss.post(f"{PATH}/import", json={"csv": SHEET, "apply": True}))
    download = boss.get(f"{PATH}/export.csv")
    assert download.headers["content-type"].startswith("text/csv") and "attachment" in download.headers["content-disposition"]
    assert "สมชาย" in download.content.decode("utf-8-sig")
    assert error(boss.post(f"{PATH}/ranges/{number}/remove", json={})) == "use_ip_plan"
    key = data(boss.post(PATH, json={"key": "", "fields": {"name": "UPS2"}}))["saved"]
    data(boss.post(f"{PATH}/remove", json={"key": key}))
    rows = [r for r in site.store.list_audit(50) if r.action.startswith(("asset_", "range_", "ip_plan"))]
    assert {r.action for r in rows} == {"asset_save", "asset_remove", "asset_import", "asset_export",
                                        "ip_plan_save"}
    assert "OWNER-CANARY" not in json.dumps([r.detail for r in rows], ensure_ascii=False)


def test_who_and_from_where():
    site = Site()
    anyone = TestClient(site.app, base_url=ORIGIN, client=("127.0.0.1", 1), headers={"origin": ORIGIN})
    for client in (site.signed("mint"), anyone):
        for reply in (client.get(PATH), client.get(f"{PATH}/export.csv"),
                      client.post(PATH, json={"key": "pc-1", "fields": {}}), client.post(f"{PATH}/ranges", json=a_range()),
                      client.post(f"{PATH}/import", json={"csv": SHEET, "apply": True}),
                      client.post(f"{PATH}/ranges/1/suggest", json={})):
            assert reply.status_code in (401, 403)
    boss = site.signed("boss")
    for headers in ({"origin": "https://evil.example"}, {"x-forwarded-for": "1.2.3.4"}):
        assert boss.post(f"{PATH}/ranges", headers=headers, json=a_range()).status_code == 403
    assert boss.get(f"{PATH}/export.csv", headers={"x-forwarded-for": "1.2.3.4"}).status_code == 403
    assert site.book.view()["plan"]["ranges"] == []


def test_the_behind_rules_come_from_a_config_and_a_bad_config_never_turns_a_rule_off(tmp_path):         # T-46 (rules from config)
    from floormon.assets.register import RULES, rules_from, rules_from_file
    cfg = tmp_path / "asset_rules.yaml"
    cfg.write_text("update_days: 30\nwarranty_soon_days: 10\nupdate_kinds: [pc, printer]\n", encoding="utf-8")
    rules, problem = rules_from_file(cfg)
    assert problem == "" and rules["update_days"] == 30 and rules["update_kinds"] == ("pc", "printer") and rules["version"] == RULES["version"]
    row = {"kind": "printer", "last_update": "2026-10-01"}
    today = datetime(2026, 12, 8).date()
    assert flags(row, today) == [] and flags(row, today, rules) == ["update_old"]                    # the same row, the rule from the file
    for bad in ("update_days: 0", "update_days: '30'", "update_days: true", "update_days: 99999", "update_kinds: []", "update_kinds: [toaster]", "update_kinds: pc",
                "mystery_key: 1", "- a\n- b", ": : :", "update_days: 30\nwarranty_soon_days: -1"):
        cfg.write_text(bad, encoding="utf-8")
        got, problem = rules_from_file(cfg)
        assert problem and got["update_days"] == RULES["update_days"] and got["update_kinds"] == tuple(RULES["update_kinds"]), bad       # the whole file is refused
    cfg.write_text("update_days: 30\n" + "x: 1\n" * 2000, encoding="utf-8")
    assert rules_from_file(cfg)[1]
    assert rules_from_file(tmp_path / "nope.yaml") == (rules_from(None), "missing_rules")
    book = AssetBook(None, lambda: [], rules_path=cfg)
    assert book.view()["rules_problem"] and book.view()["rules"]["update_days"] == RULES["update_days"]


def test_rules_config_second_round(tmp_path):                                                      # T-46 checker round 1
    from floormon.assets.register import RULES, flags, rules_from_file
    cfg = tmp_path / "asset_rules.yaml"
    cfg.write_text("update_kinds: [router, pc]\n", encoding="utf-8")
    assert rules_from_file(cfg)[1] == "" and "router" in rules_from_file(cfg)[0]["update_kinds"]          # the same kinds as the floor plans
    cfg.write_text("update_kinds: [nas]\n", encoding="utf-8")
    assert rules_from_file(cfg)[1] == "bad_rules"
    assert rules_from_file(tmp_path / "typo.yaml")[1] == "missing_rules" and rules_from_file(tmp_path)[1] == "missing_rules"
    cfg.write_text("update_days: 0\nupdate_days: 30\n", encoding="utf-8")                           # the later value must not win silently
    assert rules_from_file(cfg)[1] == "unreadable_rules"
    today = datetime(2026, 12, 8).date()
    assert flags({"kind": "pc", "last_update": "2026-01-01"}, today, {"update_days": 5}) == ["update_old"]    # a partial dict keeps the other defaults
    assert flags({"kind": "pc", "warranty_until": "2026-12-20"}, today, {}) == ["warranty_soon", "update_unknown"] and RULES["update_days"] == 90
