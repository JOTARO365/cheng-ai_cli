"""One MAC per device: the address book (which learns and judges), the device table (which keeps it) and the relocation checker, wired as the server wires them."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

from floormon.devices.addresses import AddressBook, SharedMacs, watch
from floormon.devices.relocation.store import MemoryStore
from floormon.devices.relocation.tickets import MoveTickets
from floormon.devices.relocation.watcher import RelocationWatcher

T0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
OLD, NEW = "A4-BB-CC-00-00-01", "A4-BB-CC-00-00-99"


class World:
    def __init__(self, path=None):
        self.now, self.answer, self.table = [T0], [OLD], MemoryStore()
        self.rows = [{"id": "pc-1", "name": "PC 1", "kind": "pc", "source": "user", "ip": "192.168.1.21", "status": "OK", "room": "", "floor": ""}]
        self.book = AddressBook(path, lambda: self.rows, resolve=lambda ip: self.answer[0], scan=lambda: {"devices": []}, clock=lambda: self.now[0], macs=SharedMacs(self.table))

        class Where:
            def current(self, device_id):
                return {"location_id": "room-a", "source": "device", "confidence": 1.0}
        tickets = MoveTickets(lambda a, d: ({}, True), lambda: [], watched=lambda d: False, clock=lambda: self.now[0])
        self.watcher = RelocationWatcher(lambda: self.rows, Where(), tickets, owner_of=self.book.owner_at, clock=lambda: self.now[0], store=self.table)

    def round(self):
        self.now[0] += timedelta(hours=1)
        self.book.check()
        return [g["event"]["kind"] for g in self.watcher.check()]

    def mac(self):
        return self.table.macs().get("pc-1", "")


def test_the_book_learns_into_the_table_and_a_replacement_is_a_conflict_until_it_is_accepted():
    w = World()
    assert w.round() == [] and w.mac() == "a4:bb:cc:00:00:01"
    w.answer[0] = NEW
    assert w.round() == ["ip_conflict"] and w.mac() == "a4:bb:cc:00:00:01"            # not taken over by itself
    w.book.accept("boss", "pc-1", NEW)
    assert w.mac() == "a4:bb:cc:00:00:99" and w.table.mac_meta["pc-1"]["confirmed_by"] == "boss"
    assert w.round() == ["resolved"]


def test_clearing_on_the_floor_plan_makes_the_book_learn_the_next_answer_and_ends_the_conflict():
    w = World()
    w.round()
    w.answer[0] = NEW
    w.round()
    assert w.table.clear_mac("pc-1", "a4:bb:cc:00:00:01")
    kinds = w.round() + w.round()
    assert w.mac() == "a4:bb:cc:00:00:99" and kinds == ["resolved"] and w.book.listed()["devices"][0]["finding"] is None


def test_confirming_on_the_floor_plan_shows_on_the_address_page():
    w = World()
    w.round()
    assert w.table.confirm_mac("pc-1", "a4:bb:cc:00:00:01", "boss")
    assert w.book.listed()["devices"][0]["accepted_by"] == "boss"


def test_what_the_file_remembered_moves_to_the_table_once_and_a_cleared_mac_does_not_come_back_from_the_file(tmp_path):
    path = tmp_path / "book.json"
    path.write_text(json.dumps({"known": {"pc-1": {"mac": NEW, "since": T0.isoformat(), "accepted_by": "boss"}}, "seen": {}, "findings": {}}), encoding="utf-8")
    w = World(path)
    w.answer[0] = ""
    w.round()
    assert w.mac() == "a4:bb:cc:00:00:99" and w.table.mac_meta["pc-1"]["confirmed_by"] == "boss"
    w.table.clear_mac("pc-1", "a4:bb:cc:00:00:99")
    again = AddressBook(path, lambda: w.rows, resolve=lambda ip: "", macs=SharedMacs(w.table))       # the server starts again
    again.check()
    assert w.mac() == ""


def test_a_silent_remembered_device_is_searched_for_but_not_every_round():
    w = World()
    w.round()
    w.answer[0] = ""
    scans = []
    w.book._scan = lambda: scans.append(1) or {"devices": [{"mac": OLD, "ip": "192.168.1.50"}]}
    told = []

    async def go():
        task = asyncio.create_task(watch(w.book, lambda kind, params: told.append(kind), every=0.01, find_every=1000))
        await asyncio.sleep(0.15)
        task.cancel()
    asyncio.run(go())
    assert scans == [1] and told == ["address_moved"]


def test_only_the_owner_or_a_granted_account_accepts_new_hardware_on_the_address_page():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from floormon.server.address_api import create_router
    w = World()
    w.round()
    w.answer[0] = NEW
    w.round()
    who = {}

    class Verifier:
        def verify(self, request):
            return dict(who)
    app = FastAPI()
    app.include_router(create_router(book=w.book, verifier=Verifier(), allowed_origins=frozenset({"http://127.0.0.1:8765"}), granted=w.table.granted))
    client = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))
    accept = lambda: client.post("/api/v1/addresses/pc-1/accept", json={"mac": NEW}, headers={"origin": "http://127.0.0.1:8765"}).status_code
    for user, role in (("ann", "it_admin"), ("bob", "it_staff")):
        who.update(user_id=user, role=role)
        assert accept() == 403 and client.get("/api/v1/addresses").json()["data"]["can_accept"] is False
    w.table.set_grant("bob", True, "boss")
    assert client.get("/api/v1/addresses").json()["data"]["can_accept"] is True and accept() == 200


def test_a_moved_device_with_another_machine_on_its_old_address_is_told_once_each_not_for_ever():
    w = World()
    w.round()
    w.answer[0] = NEW
    w.book._scan = lambda: {"devices": [{"mac": OLD, "ip": "192.168.1.50"}]}
    kinds = []
    for _ in range(4):
        w.now[0] += timedelta(hours=1)
        kinds += [f["kind"] for f in w.book.check()] + [f["kind"] for f in w.book.find_moved()]
    assert kinds == ["changed", "moved"] and w.book.moved_to("pc-1") == "192.168.1.50" and w.book.in_conflict("pc-1")


def test_the_warnings_go_on_when_the_table_is_away():
    w = World()
    w.round()

    class Away:
        def known(self):
            raise RuntimeError("down")

        def put(self, *a, **k):
            raise RuntimeError("down")

        def drop(self, *a):
            raise RuntimeError("down")
    w.book.macs, w.answer[0] = Away(), NEW
    assert [f["kind"] for f in w.book.check()] == ["changed"]


def test_an_accepted_mac_in_the_old_file_wins_over_one_the_table_only_learned_and_the_file_is_kept_aside(tmp_path):
    path = tmp_path / "book.json"
    path.write_text(json.dumps({"known": {"pc-1": {"mac": NEW, "since": T0.isoformat(), "accepted_by": "boss"}}, "seen": {}, "findings": {}}), encoding="utf-8")
    w = World(path)
    assert w.table.put_mac("pc-1", "a4:bb:cc:00:00:01")                          # learned by an earlier version, nobody confirmed it
    w.answer[0] = ""
    w.round()
    assert w.mac() == "a4:bb:cc:00:00:99" and (tmp_path / "book.json.before-table").exists()


def test_the_floor_plan_card_shows_a_conflict_at_once_and_refuses_to_confirm_the_old_mac():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from floormon.server.monitor_api import create_router
    from floormon.bus import Bus
    from floormon.server.run import _LabStore as LabStore
    w = World()
    w.round()
    w.answer[0] = NEW
    w.book.check()                                                               # the checker has not run yet

    class Verifier:
        def verify(self, request):
            return {"user_id": "boss", "role": "owner"}
    app = FastAPI()
    app.include_router(create_router(store=LabStore(), bus=Bus(), floor_data={"rooms": [], "devices": []}, user_floors=None, verifier=Verifier(), allowed_origins=frozenset({"http://127.0.0.1:8765"}),
                                     device_flags=w.table, in_conflict=w.book.in_conflict))
    client = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))
    assert client.get("/api/v1/devices/macs").json()["data"]["devices"]["pc-1"]["state"] == "ip_conflict"
    done = client.post("/api/v1/devices/pc-1/mac/confirm", json={"mac": "a4:bb:cc:00:00:01"}, headers={"origin": "http://127.0.0.1:8765"})
    assert done.status_code == 409 and w.table.mac_meta["pc-1"]["confirmed_by"] == ""


def test_missing_floors_never_wipe_the_table_only_taking_a_device_off_a_plan_does():
    w = World()
    w.round()
    w.table.set_ot("pc-1", True)
    w.rows.clear()                                                               # a wrong folder, a floor that cannot be read, a save half done
    w.book.check()
    assert w.mac() == "a4:bb:cc:00:00:01"
    w.book.forget({"pc-1"})
    w.watcher.forget({"pc-1"})
    assert w.mac() == "" and w.table.flags() == {"pc-1": True} and w.watcher.state_of("pc-1") == "normal"      # OT is kept


def test_a_randomised_mac_on_the_address_is_a_conflict_that_the_checker_tells():
    w = World()
    w.round()
    w.answer[0] = "DA-BB-CC-00-00-05"
    assert w.round() == ["ip_conflict"] and not w.book.in_conflict("pc-1")       # the address book says nothing, so the checker's message is not silenced
    w.answer[0] = OLD
    assert w.round() == ["resolved"]


def test_saving_or_deleting_a_floor_forgets_only_what_was_taken_off(tmp_path):
    import copy
    from floormon.bus import Bus
    from floormon.server.app import create_app
    from floormon.server.auth import _StubVerifier
    from floormon.server.run import _LabStore
    from floormon.userfloors.model import parse_plan
    from floormon.userfloors.monitor import FloorService
    from floormon.userfloors.store import FloorStore
    from tests.floormon.test_monitor_api import FLOOR, PLAN
    files = FloorStore(tmp_path / "floors")
    two = {**PLAN, "devices": PLAN["devices"] + [{"id": "pc-2", "type": "pc", "pos": [2, 2], "ip": "192.168.1.22"}]}
    files.save("u-0000abcd", parse_plan(two))
    store, bus, floor_data, told = _LabStore(), Bus(), copy.deepcopy(FLOOR), []
    floors = FloorService(files, store=store, bus=bus, floor_data=floor_data)
    create_app(store=store, bus=bus, floor_data=floor_data, user_floors=floors, verifier=_StubVerifier(), allowed_origins=frozenset(), monitoring=True)
    assert floors.on_removed is not None                                         # the server wires it
    floors.on_removed = told.append
    first = PLAN["devices"][0]["id"]
    smaller = {**two, "devices": two["devices"][1:]}

    async def go():
        await floors.update("u-0000abcd", parse_plan(smaller))
        await floors.delete("u-0000abcd")
        await floors.stop_all()
    asyncio.run(go())
    assert told[0] == {first} and told[1] == {"pc-2"}


def test_a_device_removed_while_the_network_is_being_asked_is_not_learned_again():
    w = World()
    gone = []

    def resolve(ip):                                                             # the plan is saved without it while we wait for the answer
        gone.append(w.rows.pop()) if w.rows else None
        w.book.forget({"pc-1"})
        return OLD
    w.book._resolve = resolve
    w.book.check()
    assert gone and w.mac() == ""


def test_the_table_being_away_when_a_device_is_removed_is_tried_again():
    w = World()
    w.round()
    real, down = w.table.forget, [True]

    def forget(device_id, keep_mac=False):
        if down[0]:
            raise RuntimeError("down")
        real(device_id, keep_mac=keep_mac)
    w.table.forget = forget
    w.rows.clear()
    w.book.forget({"pc-1"})
    assert w.mac() != ""
    down[0] = False
    w.book.check()
    assert w.mac() == ""


def test_a_removal_by_someone_without_the_mac_right_keeps_the_mac():
    from floormon.devices.relocation.store import MemoryStore
    store = MemoryStore()
    store.put_mac("pc-1", "aa:bb:cc:dd:ee:ff", by="boss", name="PC", kind="pc")
    store.forget("pc-1", keep_mac=True)
    assert store.macs()["pc-1"] == "aa:bb:cc:dd:ee:ff"
    store.forget("pc-1")
    assert store.macs()["pc-1"] == ""
