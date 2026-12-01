"""
tests/floormon/test_addresses.py
--------------------------------
Remembering the hardware behind each device's address: conflicts, replacements,
moves, IT's decision, the routes and the watch loop.  The network is a stand-in:
nothing is asked or scanned for real.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_addresses.py -q
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import AccountService
from floormon.devices import addresses
from floormon.devices.addresses import AddressBook, AddressError
from floormon.probes import lan_scan
from floormon.server import auth
from floormon.server.app import create_app
from floormon.server.run import _LabStore
from floormon.work import notices

ORIGIN = "http://127.0.0.1:8765"
A, B, C = "00-11-22-AA-AA-01", "00-11-22-BB-BB-02", "00-11-22-CC-CC-03"
RANDOM = "DA-11-22-33-44-55"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


def row(device_id, ip, source="user"):
    return {"id": device_id, "name": device_id.upper(), "ip": ip, "source": source,
            "room": "บัญชี", "floor": "Office"}


class Net:
    """What answers at each address, and a clock."""

    def __init__(self, tmp_path=None):
        self.rows = [row("prn-1", "192.168.1.20"), row("pc-1", "192.168.1.30")]
        self.at = {"192.168.1.20": A, "192.168.1.30": B}
        self.now = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
        self.asked: list[str] = []
        self.lan: list[tuple[str, str]] = []
        self.scans = 0
        self.path = tmp_path / "devices" / "addresses.json" if tmp_path else None
        self.book = self.new()

    def new(self):
        return AddressBook(self.path, lambda: self.rows, resolve=self.resolve, scan=self.scan,
                           clock=lambda: self.now)

    def resolve(self, ip):
        self.asked.append(ip)
        return self.at.get(ip, "")

    def scan(self):
        self.scans += 1
        return {"devices": [{"ip": i, "mac": m} for i, m in self.lan]}

    def check(self, minutes=1):
        self.now += timedelta(minutes=minutes)
        return self.book.check()

    def one(self, device_id="prn-1"):
        return next(d for d in self.book.listed()["devices"] if d["device_id"] == device_id)


def kinds(found):
    return [(f["device_id"], f["kind"]) for f in found]


@pytest.mark.parametrize("mac, stable", [
    (A, True), (RANDOM, False), ("02-00-00-00-00-01", False), ("01-00-5E-00-00-01", False),
    ("00-00-00-00-00-00", False), ("", False), ("zz-11-22-33-44-55", False), ("00-11", False)])
def test_which_addresses_identify_a_machine(mac, stable):
    assert addresses.is_stable(mac) is stable


def test_the_first_sight_is_remembered_quietly():
    net = Net()
    assert net.check() == []
    assert net.one()["mac"] == A and net.one()["state"] == "answers" and net.one()["finding"] is None
    assert net.check() == [] and net.book.listed()["checked_at"]


def test_a_replacement_is_one_finding():
    net = Net()
    net.check()
    net.at["192.168.1.20"] = C
    found = net.check()
    assert kinds(found) == [("prn-1", "changed")]
    assert found[0]["expected"] == A and found[0]["found"] == C
    for _ in range(5):
        assert net.check() == []                              # told once
    assert net.one()["mac"] == A                              # not overwritten by itself


def test_two_machines_taking_turns_are_a_conflict():
    net = Net()
    net.check()
    net.at["192.168.1.20"] = C
    assert kinds(net.check()) == [("prn-1", "changed")]
    net.at["192.168.1.20"] = A
    found = net.check()
    assert kinds(found) == [("prn-1", "shared")]
    assert found[0]["expected"] == A and found[0]["found"] == C
    for mac in (C, A, C, A):
        net.at["192.168.1.20"] = mac
        assert net.check() == []                              # still one conflict
    assert net.one()["finding"]["kind"] == "shared"
    net.at["192.168.1.20"] = A
    assert net.check(minutes=20) == [] and net.one()["finding"] is None     # it stopped


def test_changes_far_apart_are_not_a_conflict():
    net = Net()
    net.check()
    net.at["192.168.1.20"] = C
    net.check(minutes=60)
    net.at["192.168.1.20"] = A
    assert net.check(minutes=60) == [] and net.one()["finding"] is None


def test_one_that_comes_back_before_anyone_looked_is_fine():
    net = Net()
    net.check()
    net.at["192.168.1.20"] = ""
    net.check()
    assert net.one()["state"] == "silent" and net.one()["finding"] is None


def test_another_devices_hardware_at_this_address():
    net = Net()
    net.check()
    net.at["192.168.1.20"] = B
    found = net.check()
    assert kinds(found) == [("prn-1", "changed")] and found[0]["owner"] == "pc-1"
    assert net.one()["finding"]["owner_name"] == "PC-1"
    fresh = Net()
    fresh.at = {"192.168.1.30": B}
    fresh.check()
    fresh.at["192.168.1.20"] = B
    assert kinds(fresh.check()) == [("prn-1", "other_device")] and fresh.one()["mac"] == ""
    fresh.at["192.168.1.20"] = A
    assert fresh.check() == [] and fresh.one()["mac"] == A and fresh.one()["finding"] is None


def test_random_addresses_identify_nothing():
    net = Net()
    net.at["192.168.1.20"] = RANDOM
    assert net.check() == [] and net.one()["mac"] == "" and net.one()["state"] == "random"
    net.at["192.168.1.20"] = A
    net.check()
    net.at["192.168.1.20"] = RANDOM
    assert net.check() == [] and net.one()["mac"] == A


def test_only_the_users_own_private_devices_are_asked():
    net = Net()
    net.rows += [row("lab", "192.168.1.99", "lab"), row("web", "8.8.8.8"), row("none", "")]
    net.check()
    assert sorted(net.asked) == ["192.168.1.20", "192.168.1.30"]
    states = {d["device_id"]: d["state"] for d in net.book.listed()["devices"]}
    assert states["none"] == "no_address" and states["web"] == "not_checked" and "lab" not in states


def test_a_network_that_cannot_be_asked():
    net = Net()
    net.book._resolve = lambda ip: None
    assert net.check() == [] and net.one()["state"] == "cannot_ask"


def test_a_changed_plan_address_starts_the_history_again():
    net = Net()
    net.check()
    net.at["192.168.1.20"] = C
    net.check()
    net.rows[0] = row("prn-1", "192.168.1.21")
    net.at["192.168.1.21"] = A
    assert net.check() == [] and net.one()["finding"] is None and net.one()["mac"] == A


def test_a_device_taken_off_the_plan_is_forgotten():
    net = Net()
    net.check()
    net.rows = [net.rows[1]]
    net.check()
    assert "prn-1" not in net.book._book()["known"]


# ── moved ───────────────────────────────────────────────────────────────────

def test_hardware_found_at_another_address():
    net = Net()
    net.check()
    net.at.pop("192.168.1.20")
    net.lan = [("192.168.1.77", A), ("192.168.1.30", B), ("192.168.1.88", C)]
    found = net.book.find_moved()
    assert kinds(found) == [("prn-1", "moved")] and found[0]["found_ip"] == "192.168.1.77"
    net.now += timedelta(minutes=1)
    assert net.book.find_moved() == []
    net.check()
    assert net.one()["finding"]["kind"] == "moved"            # nothing answers at the old one
    net.at["192.168.1.20"] = A
    net.check()
    assert net.one()["finding"] is None


def test_still_at_its_address_is_not_moved():
    net = Net()
    net.check()
    net.lan = [("192.168.1.20", A), ("192.168.1.77", A)]
    assert net.book.find_moved() == []


def test_scans_are_not_repeated_at_once_and_failures_are_said():
    net = Net()
    net.check()
    net.book.find_moved()
    net.book.find_moved()
    assert net.scans == 1
    net.now += timedelta(seconds=30)
    net.book.find_moved()
    assert net.scans == 2

    def broken():
        raise lan_scan.LanScanError("no network")

    net.book._scan = broken
    net.now += timedelta(seconds=30)
    with pytest.raises(AddressError) as caught:
        net.book.find_moved()
    assert caught.value.code == "scan_unavailable"


# ── accepting ───────────────────────────────────────────────────────────────

def test_accepting_new_hardware():
    net = Net()
    net.check()
    net.at["192.168.1.20"] = C
    net.check()
    net.book.accept("boss", "prn-1", C)
    assert net.one()["mac"] == C and net.one()["accepted_by"] == "boss" and net.one()["finding"] is None
    assert net.check() == []


def test_accepting_moves_the_hardware_from_its_old_device():
    net = Net()
    net.check()
    net.at["192.168.1.20"] = B
    net.check()
    net.book.accept("boss", "prn-1", B)
    assert net.one()["mac"] == B and net.one("pc-1")["mac"] == ""


@pytest.mark.parametrize("device_id, mac, expected", [
    ("prn-1", B, "changed"), ("prn-1", None, "changed"), ("prn-1", A, "changed"),
    ("pc-1", C, "nothing_to_accept"), ("ghost", C, "nothing_to_accept")])
def test_what_cannot_be_accepted(device_id, mac, expected):
    net = Net()
    net.check()
    net.at["192.168.1.20"] = C
    net.check()
    with pytest.raises(AddressError) as caught:
        net.book.accept("boss", device_id, mac)
    assert caught.value.code == expected and net.one()["mac"] == A


# ── kept between runs ───────────────────────────────────────────────────────

def test_kept_between_runs(tmp_path):
    net = Net(tmp_path)
    net.check()
    net.at["192.168.1.20"] = C
    net.check()
    again = net.new()
    assert next(d for d in again.listed()["devices"] if d["device_id"] == "prn-1")["mac"] == A
    assert again.check() == []                                 # the finding is not new again


@pytest.mark.parametrize("content", ["", "not json", "[]", '{"known": 5}', "{}"])
def test_a_damaged_file(tmp_path, content):
    net = Net(tmp_path)
    net.path.parent.mkdir(parents=True)
    net.path.write_text(content, encoding="utf-8")
    assert net.check() == [] and net.one()["mac"] == A
    assert json.loads(net.path.read_text(encoding="utf-8"))["known"]["prn-1"]["mac"] == A


def test_a_folder_that_cannot_be_written(tmp_path):
    (tmp_path / "devices").write_text("a file")
    net = Net(tmp_path)
    assert net.check() == [] and net.one()["mac"] == A


def test_the_ai_status_text_is_told_without_addresses_of_hardware():
    net = Net()
    net.check()
    net.at["192.168.1.20"] = C
    net.check()
    noted = net.book.annotate([{**net.rows[0], "note": "printer reports idle"}, net.rows[1]])
    assert noted[0]["note"] == "printer reports idle; different hardware answers at its address"
    assert "note" not in noted[1] and C not in noted[0]["note"]


@pytest.mark.parametrize("kind", ["shared", "changed", "other_device", "moved"])
@pytest.mark.parametrize("language", ["th", "en"])
def test_notices_read_well(kind, language):
    name, params = addresses.notice_of({
        "device_id": "prn-1", "name": "Printer", "kind": kind, "ip": "192.168.1.20",
        "expected": A, "found": C, "found_ip": "192.168.1.77"})
    subject, detail = notices.render(name, params, language)
    assert subject != name and "{" not in subject + detail
    assert "Printer" in subject and "192.168.1.20" in subject + detail


def test_the_watch_tells_once_and_survives_trouble():
    net = Net()
    net.check()
    told: list = []
    rounds = {"n": 0}
    real = net.book.check

    def check():
        rounds["n"] += 1
        if rounds["n"] == 2:
            raise RuntimeError("boom")
        net.at["192.168.1.20"] = C
        net.now += timedelta(minutes=1)
        return real()

    net.book.check = check

    async def scenario():
        task = asyncio.create_task(addresses.watch(net.book, lambda k, p: told.append(k), every=0.02))
        while rounds["n"] < 5:
            await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(asyncio.wait_for(scenario(), 20))
    assert told == ["address_changed"]


# ── routes ──────────────────────────────────────────────────────────────────

class Site:
    def __init__(self, monkeypatch):
        self.accounts = AccountService(MemoryRepo())
        boss = self.accounts.create_first_owner("boss", "Boss", "owner-test-pass-71")
        for name, role in (("sam", "it_staff"), ("mint", "dept_member")):
            self.accounts.create_user(boss, username=name, name=name.title(), role=role, dept="it",
                                      password="staff-test-pass-54")
            self.accounts.repo.update_user(name, must_change=False)
        self.store = _LabStore()
        self.app = create_app(store=self.store, floor_data={"rooms": [], "devices": [], "links": []},
                              accounts=self.accounts, monitoring=True, public_base_url=ORIGIN,
                              allowed_origins=frozenset({ORIGIN}))
        self.net = Net()
        book = self.app.state.addresses
        assert book.path is None                     # nothing is written unless run.py asks
        book._rows = lambda: self.net.rows
        book._resolve, book._scan, book._clock = self.net.resolve, self.net.scan, lambda: self.net.now
        self.told: list = []
        monkeypatch.setattr(notices, "send", lambda state, kind, params: self.told.append(kind))

    def signed(self, name):
        client = TestClient(self.app, base_url=ORIGIN, client=("127.0.0.1", 50000), headers={"origin": ORIGIN})
        password = "owner-test-pass-71" if name == "boss" else "staff-test-pass-54"
        assert client.post("/api/v1/auth/login",
                           json={"username": name, "password": password}).status_code == 200
        return client


PATH = "/api/v1/addresses"


def error(reply):
    return reply.json()["error"]["code"]


def test_the_whole_way(monkeypatch):
    site = Site(monkeypatch)
    sam, boss = site.signed("sam"), site.signed("boss")
    assert sam.get(PATH).json()["data"]["can_accept"] is False and site.net.asked == []
    first = sam.post(PATH + "/check", json={})
    assert first.status_code == 200 and first.json()["data"]["new"] == 0
    site.net.at["192.168.1.20"] = C
    site.net.now += timedelta(minutes=1)
    second = sam.post(PATH + "/check", json={}).json()["data"]
    assert second["new"] == 1 and site.told == ["address_changed"]
    assert error(sam.post(PATH + "/prn-1/accept", json={"mac": C})) == "not_an_approver"
    assert error(boss.post(PATH + "/prn-1/accept", json={"mac": B})) == "changed"
    done = boss.post(PATH + "/prn-1/accept", json={"mac": C})
    assert done.status_code == 200 and done.json()["data"]["devices"][0]["finding"] is None
    audit = [r for r in site.store.list_audit(20) if r.action == "address_accept"]
    assert audit[0].actor == "boss" and audit[0].detail["mac"] == C
    site.net.lan = [("192.168.1.99", B)]
    assert sam.post(PATH + "/find", json={}).json()["data"]["new"] == 1


def test_who_and_from_where(monkeypatch):
    site = Site(monkeypatch)
    anyone = TestClient(site.app, base_url=ORIGIN, client=("127.0.0.1", 1), headers={"origin": ORIGIN})
    for client in (site.signed("mint"), anyone):
        for reply in (client.get(PATH), client.post(PATH + "/check", json={}),
                      client.post(PATH + "/find", json={}),
                      client.post(PATH + "/prn-1/accept", json={"mac": A})):
            assert reply.status_code in (401, 403)
    boss = site.signed("boss")
    for headers in ({"origin": "https://evil.example"}, {"x-forwarded-for": "1.2.3.4"}):
        assert boss.post(PATH + "/check", json={}, headers=headers).status_code == 403
    assert site.net.asked == [] and site.net.scans == 0
    # An address in the request is not a way to make the server ask it.
    boss.post(PATH + "/check", json={"ip": "192.168.1.200"})
    assert "192.168.1.200" not in site.net.asked


def test_a_broken_look_says_so_without_details(monkeypatch):
    site = Site(monkeypatch)

    def broken(ip):
        raise RuntimeError("secret-detail")

    site.app.state.addresses._resolve = broken
    reply = site.signed("boss").post(PATH + "/check", json={})
    assert reply.status_code == 500 and "secret-detail" not in reply.text
