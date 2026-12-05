"""
tests/floormon/test_inventory.py
--------------------------------
T-101: what is installed, how old each device is, what its settings are, and where they differ from the
baseline.  Every difference is written to the device's history, with whether a change request covers it.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_inventory.py -q
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from floormon.change.repo import MemoryRepo
from floormon.change.service import Changes
from floormon.inventory import rules
from floormon.inventory.book import Inventory
from floormon.inventory.rules import InventoryError

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
ROWS = [
    {"device_id": "pc-1", "name": "Accounting PC 1", "kind": "pc", "warranty_until": "2027-06-01"},
    {"device_id": "srv-1", "name": "File server", "kind": "server", "warranty_until": "2026-01-01"},
    {"device_id": "prn-1", "name": "Printer 2F", "kind": "printer", "warranty_until": ""},
    {"device_id": "", "name": "A spare laptop with no id", "kind": "laptop", "warranty_until": ""},
]


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


@pytest.fixture()
def clock():
    return Clock()


@pytest.fixture()
def book(tmp_path, clock):
    return Inventory(tmp_path / "inventory.json", lambda: ROWS, clock=clock)


ME = dict(by="it1")


# ── rules ───────────────────────────────────────────────────────────────────

def test_the_end_of_life_comes_from_the_kind_and_the_purchase_date_unless_set_by_hand():
    today = date(2026, 12, 5)
    found = rules.lifecycle("laptop", {"purchased": "2022-12-01", "stage": "active"}, "", today)
    assert found["end_of_life"] == "2026-12-01" and "end_of_life_passed" in found["flags"] and "4 years" in found["basis"]
    assert rules.lifecycle("laptop", {"purchased": "2023-03-01", "stage": "active"}, "", today)["flags"] == ["end_of_life_soon"] or \
        "end_of_life_soon" in rules.lifecycle("laptop", {"purchased": "2023-03-01", "stage": "active"}, "", today)["flags"]
    assert rules.lifecycle("laptop", {"purchased": "2025-01-01", "stage": "active"}, "", today)["flags"] == []
    by_hand = rules.lifecycle("laptop", {"purchased": "2020-01-01", "eol_override": "2030-01-01", "stage": "active"}, "", today)
    assert by_hand["end_of_life"] == "2030-01-01" and by_hand["basis"] == "set by hand" and by_hand["flags"] == []
    assert rules.lifecycle("pc", {"purchased": "2024-02-29"}, "", today)["end_of_life"] == "2029-02-28"      # 29 February


def test_unknown_end_of_life_retired_and_out_of_warranty_are_flagged_only_when_they_apply():
    today = date(2026, 12, 5)
    assert "end_of_life_unknown" in rules.lifecycle("pc", {"stage": "active"}, "", today)["flags"]
    assert "end_of_life_unknown" not in rules.lifecycle("pc", {"stage": "disposed"}, "", today)["flags"]
    assert rules.lifecycle("pc", {"stage": "retired"}, "", today)["flags"] == ["retired_not_disposed"]
    assert "out_of_warranty" in rules.lifecycle("pc", {"stage": "active", "purchased": "2025-01-01"}, "2026-01-01", today)["flags"]
    assert "out_of_warranty" not in rules.lifecycle("pc", {"stage": "retired"}, "2026-01-01", today)["flags"]
    assert rules.lifecycle("scanner", {"purchased": "2020-01-01"}, "", today)["end_of_life"] == ""            # a kind with no expected life


def test_the_software_policy_uses_names_and_wildcards_without_regard_to_case():
    policy = {"allowed": ["microsoft *", "7-zip"], "prohibited": ["*torrent*", "teamviewer"]}
    items = [{"name": "Microsoft Office", "version": "16"}, {"name": "7-Zip", "version": "23"}, {"name": "uTorrent", "version": "3"},
             {"name": "TeamViewer", "version": "15"}, {"name": "Notepad++", "version": "8"}]
    assert rules.software_flags(items, policy) == [{"name": "uTorrent", "version": "3", "flag": "prohibited"},
                                                  {"name": "TeamViewer", "version": "15", "flag": "prohibited"},
                                                  {"name": "Notepad++", "version": "8", "flag": "unlisted"}]
    assert rules.software_flags(items, {"allowed": [], "prohibited": []}) == []                               # no policy: no opinion


def test_drift_tells_wrong_from_never_reported_and_ignores_case_and_spaces():
    expected = {"firewall": "on", "bitlocker": "on", "smb1": "off"}
    assert rules.drift(expected, {"firewall": " ON ", "bitlocker": "off"}) == [
        {"key": "bitlocker", "expected": "on", "actual": "off", "state": "differs"},
        {"key": "smb1", "expected": "off", "actual": None, "state": "unknown"}]
    assert [d["state"] for d in rules.drift(expected, None)] == ["unknown"] * 3


@pytest.mark.parametrize("values", [{"admin_password": "x"}, {"api_token": "x"}, {"Firewall": "on"}, {"a b": "x"}, {"x": "a\x00b"}, {"x": "y" * 121},
                                    {f"k{i}": "v" for i in range(101)}, [], "firewall=on"])
def test_settings_that_could_hold_a_secret_or_are_malformed_are_refused(values):
    with pytest.raises(InventoryError):
        rules.config_values(values)


def test_booleans_and_numbers_become_text():
    assert rules.config_values({"firewall": True, "rdp": False, "min_length": 12}) == {"firewall": "on", "rdp": "off", "min_length": "12"}


@pytest.mark.parametrize("items", [{"name": "x"}, [{"name": ""}], [{"name": 5}], [{"name": "ok\x00"}], [{"name": "a", "version": "v" * 61}], ["x"], [{"name": "n" * 121}],
                                   [{"name": f"p{i}"} for i in range(1501)]])
def test_bad_software_lists_are_refused(items):
    with pytest.raises(InventoryError):
        rules.software_items(items)


def test_a_software_list_has_no_duplicates_and_is_in_name_order():
    assert rules.software_items([{"name": "Zip"}, {"name": "alpha", "version": "1"}, {"name": "ALPHA", "version": "2"}]) == [
        {"name": "ALPHA", "version": "2"}, {"name": "Zip", "version": ""}]


# ── reports and history ─────────────────────────────────────────────────────

def test_the_first_report_is_the_starting_point_and_the_next_one_says_what_changed(book, clock):
    first = book.report_software("pc-1", [{"name": "Office", "version": "16"}, {"name": "7-Zip", "version": "22"}], **ME)
    assert first["first_report"] and first["added"] == ["7-Zip", "Office"] and book.device("pc-1")["history"] == []        # nothing is "new" the first time
    clock.now += timedelta(days=1)
    second = book.report_software("pc-1", [{"name": "Office", "version": "16"}, {"name": "7-Zip", "version": "23"}, {"name": "uTorrent", "version": "3"}], **ME)
    assert second["added"] == ["uTorrent"] and second["changed"] == ["7-Zip 22 -> 23"] and second["removed"] == []
    history = book.device("pc-1")["history"]
    assert len(history) == 1 and history[0]["kind"] == "software" and history[0]["by"] == "it1" and history[0]["covered_by"] == []
    third = book.report_software("pc-1", [{"name": "Office", "version": "16"}], **ME)
    assert sorted(third["removed"]) == ["7-Zip", "uTorrent"]


def test_software_flags_follow_the_policy_and_the_policy_has_versions(book):
    book.report_software("pc-1", [{"name": "uTorrent"}, {"name": "Office"}], **ME)
    assert book.device("pc-1")["software"]["flags"] == []
    policy = book.set_policy(["office"], ["*torrent*"], by="admin1")
    assert policy["version"] == 1
    assert book.device("pc-1")["software"]["flags"] == [{"name": "uTorrent", "version": "", "flag": "prohibited"}]
    assert book.set_policy(["office"], ["*torrent*"], by="admin1")["version"] == 1                      # nothing changed: no new version
    assert book.set_policy(["office"], [], by="admin1")["version"] == 2


def test_a_settings_change_is_recorded_and_is_unplanned_when_no_change_request_covers_it(tmp_path, clock):
    covering_calls = []
    book = Inventory(tmp_path / "i.json", lambda: ROWS, clock=clock, covering=lambda labels, moment: (covering_calls.append(labels) or []))
    book.report_config("srv-1", {"firewall": "on", "rdp": "off"}, **ME)
    clock.now += timedelta(hours=3)
    result = book.report_config("srv-1", {"firewall": "off", "rdp": "off", "smb1": "on"}, **ME)
    assert result["changes"] == [{"key": "firewall", "old": "on", "new": "off"}, {"key": "smb1", "old": None, "new": "on"}]
    assert result["unplanned"] == ["firewall", "smb1"] and covering_calls[-1] == ["File server", "srv-1"]
    view = book.device("srv-1")
    assert len(view["unplanned_recent"]) == 2 and view["history"][-1]["key"] == "smb1"
    assert [d for d in book.fleet()["devices"] if d["device_id"] == "srv-1"][0]["unplanned_recent"] == 2


def test_a_change_covered_by_a_real_change_request_is_not_unplanned(tmp_path, clock):
    changes = Changes(MemoryRepo(), clock=clock)
    start = NOW + timedelta(hours=2)
    made = changes.create(by="it1", role="it_staff", fields={
        "title": "Turn the firewall off for the migration", "description": "Needed during the data move.", "impact": "low", "touches": ["device"],
        "affected": ["File server"], "reversible": True, "planned_start": start.isoformat(), "planned_end": (start + timedelta(hours=2)).isoformat(),
        "category": "emergency", "rollback_plan": "Turn the firewall back on from the saved settings.", "verify_steps": ["The share opens"]})
    book = Inventory(tmp_path / "i.json", lambda: ROWS, clock=clock, covering=changes.covering)
    book.report_config("srv-1", {"firewall": "on"}, **ME)
    clock.now = start + timedelta(minutes=30)
    assert book.report_config("srv-1", {"firewall": "off"}, **ME)["unplanned"] == ["firewall"]      # asked for but not approved: covers nothing
    changes.submit(made["change_id"], by="it1", role="it_staff")
    changes.approve(made["change_id"], by="admin1", role="it_admin", seen_hash=changes.get(made["change_id"])["plan_hash"], step_up_at=clock.now)
    clock.now += timedelta(minutes=10)
    assert book.report_config("srv-1", {"firewall": "on"}, **ME)["unplanned"] == []
    clock.now = start + timedelta(days=2)
    assert book.report_config("srv-1", {"firewall": "off"}, **ME)["unplanned"] == ["firewall"]       # long after the window


def test_the_report_names_where_the_device_differs_from_its_baseline_by_kind(book):
    book.set_baseline("windows-pc", ["pc", "laptop"], {"firewall": "on", "bitlocker": "on"}, by="admin1")
    book.set_baseline("everything", [], {"time_sync": "on"}, by="admin1")
    found = book.report_config("pc-1", {"firewall": "on", "bitlocker": "off"}, **ME)["drift"]
    assert [(d["baseline"], d["key"], d["state"]) for d in found] == [("everything", "time_sync", "unknown"), ("windows-pc", "bitlocker", "differs")]
    assert [d["baseline"] for d in book.report_config("prn-1", {"time_sync": "on"}, **ME)["drift"]] == []      # a printer is not a pc


def test_a_baseline_is_versioned_and_an_unchanged_save_makes_no_new_version(book):
    one = book.set_baseline("windows-pc", ["pc"], {"firewall": "on"}, by="admin1")
    assert one["version"] == 1 and book.set_baseline("windows-pc", ["pc"], {"firewall": "on"}, by="admin2")["version"] == 1
    two = book.set_baseline("windows-pc", ["pc"], {"firewall": "on", "rdp": "off"}, by="admin2")
    assert two["version"] == 2 and two["previous"][0]["version"] == 1 and two["previous"][0]["expected"] == {"firewall": "on"}
    book.remove_baseline("windows-pc", by="admin1")
    with pytest.raises(InventoryError, match="no_such_baseline"):
        book.remove_baseline("windows-pc", by="admin1")


@pytest.mark.parametrize("args", [("Bad Name", [], {"a": "b"}), ("x", "pc", {"a": "b"}), ("x", [], {}), ("x", [], {"secret_key": "v"}), ("1x", [], {"a": "b"})])
def test_bad_baselines_are_refused(book, args):
    with pytest.raises(InventoryError):
        book.set_baseline(*args, by="a")


# ── lifecycle ───────────────────────────────────────────────────────────────

def test_lifecycle_is_set_checked_and_recorded(book):
    life = book.set_lifecycle("pc-1", {"purchased": "2022-01-15", "stage": "spare"}, by="it1")
    assert life == {"purchased": "2022-01-15", "stage": "spare", "eol_override": ""}
    view = book.device("pc-1")["lifecycle"]
    assert view["stage"] == "spare" and view["end_of_life"] == "2027-01-15"
    assert book.device("pc-1")["history"][-1]["kind"] == "lifecycle"
    for bad in ({"stage": "lost"}, {"purchased": "tomorrow"}, {"eol_override": 5}, "stage=retired"):
        with pytest.raises(InventoryError):
            book.set_lifecycle("pc-1", bad, by="it1")
    n = len(book.device("pc-1")["history"])
    book.set_lifecycle("pc-1", {"stage": "spare"}, by="it1")
    assert len(book.device("pc-1")["history"]) == n                                                      # the same again: no new event


def test_warranty_comes_from_the_asset_register(book):
    assert "out_of_warranty" in book.device("srv-1")["lifecycle"]["flags"]
    assert "out_of_warranty" not in book.device("pc-1")["lifecycle"]["flags"]


# ── the file, the fleet, who may be named ───────────────────────────────────

def test_unknown_devices_and_devices_with_no_id_cannot_be_reported(book):
    for target in ("nope", "", None, 5, ["pc-1"]):
        with pytest.raises(InventoryError, match="unknown_device"):
            book.report_software(target, [], **ME)


def test_the_inventory_survives_a_restart_and_a_damaged_file_is_set_aside_not_overwritten(tmp_path, clock):
    path = tmp_path / "inv" / "inventory.json"
    one = Inventory(path, lambda: ROWS, clock=clock)
    one.report_software("pc-1", [{"name": "Office", "version": "16"}], **ME)
    one.set_baseline("b", [], {"firewall": "on"}, by="a")
    again = Inventory(path, lambda: ROWS, clock=clock)
    assert again.device("pc-1")["software"]["count"] == 1 and "b" in again.fleet()["baselines"]
    path.write_text("{ not json", encoding="utf-8")
    broken = Inventory(path, lambda: ROWS, clock=clock)
    assert broken.fleet()["baselines"] == {} and (tmp_path / "inv" / "inventory.json.unreadable").read_text() == "{ not json"
    broken.report_software("pc-1", [{"name": "Office"}], **ME)                                           # saving now does not destroy the damaged copy
    assert (tmp_path / "inv" / "inventory.json.unreadable").read_text() == "{ not json"


def test_reading_does_not_create_records_or_write_the_file(tmp_path, clock):
    path = tmp_path / "inventory.json"
    book = Inventory(path, lambda: ROWS, clock=clock)
    book.fleet()
    book.device("pc-1")
    assert not path.exists() and book._data["devices"] == {}


def test_the_fleet_puts_the_devices_that_need_attention_first_and_skips_ones_with_no_id(book):
    book.set_baseline("windows-pc", ["pc"], {"firewall": "on"}, by="admin1")
    book.report_config("pc-1", {"firewall": "off"}, **ME)
    fleet = book.fleet()
    assert [d["device_id"] for d in fleet["devices"]][0] == "pc-1" and fleet["devices"][0]["drift"] == 1
    assert {d["device_id"] for d in fleet["devices"]} == {"pc-1", "srv-1", "prn-1"}
    other = [d for d in fleet["devices"] if d["device_id"] == "prn-1"][0]
    assert other["drift"] == 0 and not other["config_reported"]            # never reported is not "off the baseline"


def test_the_history_is_capped(book, clock):
    book.report_config("pc-1", {"n": "0"}, **ME)
    for i in range(1, rules.HISTORY_MAX + 40):
        book.report_config("pc-1", {"n": str(i)}, **ME)
    assert len(book._data["devices"]["pc-1"]["history"]) == rules.HISTORY_MAX


# ── the web side ────────────────────────────────────────────────────────────

def test_the_router_checks_roles_origin_and_input(tmp_path, clock):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import floormon.server.inventory_api as module

    class Verifier:
        who = {"user_id": "it1", "role": "it_staff"}

        def verify(self, request):
            return self.who

    module._is_direct_local_browser = lambda request: True
    inventory = Inventory(tmp_path / "i.json", lambda: ROWS, clock=clock)
    app = FastAPI()
    app.include_router(module.create_router(inventory=inventory, verifier=Verifier(), allowed_origins=frozenset({"http://127.0.0.1:8785"})))
    client = TestClient(app, base_url="http://127.0.0.1:8785")
    headers = {"Origin": "http://127.0.0.1:8785"}
    assert client.post("/api/v1/inventory/pc-1/software", json={"items": [{"name": "Office", "version": "16"}]}, headers=headers).status_code == 200
    assert client.post("/api/v1/inventory/pc-1/software", json={"items": []}).status_code == 403                  # no Origin
    assert client.post("/api/v1/inventory/nope/software", json={"items": []}, headers=headers).status_code == 404
    assert client.post("/api/v1/inventory/pc-1/config", json={"values": {"admin_password": "x"}}, headers=headers).status_code == 400
    assert client.post("/api/v1/inventory/baselines", json={"name": "b", "expected": {"a": "b"}}, headers=headers).status_code == 403   # staff cannot
    assert client.post("/api/v1/inventory/policy", json={"allowed": [], "prohibited": ["x"]}, headers=headers).status_code == 403
    Verifier.who = {"user_id": "admin1", "role": "it_admin"}
    assert client.post("/api/v1/inventory/baselines", json={"name": "b", "kinds": ["pc"], "expected": {"a": "b"}}, headers=headers).json()["data"]["version"] == 1
    assert client.post("/api/v1/inventory/policy", json={"allowed": [], "prohibited": ["x"]}, headers=headers).json()["data"]["version"] == 1
    assert client.post("/api/v1/inventory/pc-1/lifecycle", json={"stage": "retired"}, headers=headers).json()["data"]["stage"] == "retired"
    listing = client.get("/api/v1/inventory").json()["data"]
    assert listing["baselines"]["b"]["version"] == 1 and any(d["device_id"] == "pc-1" for d in listing["devices"])
    assert listing["me"] == {"sub": "admin1", "role": "it_admin"}
    assert client.get("/api/v1/inventory/pc-1").json()["data"]["software"]["count"] == 1
    Verifier.who = {"user_id": "u", "role": "dept_member"}
    assert client.get("/api/v1/inventory").status_code == 403
