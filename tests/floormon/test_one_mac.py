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


def test_a_floor_that_fails_to_load_does_not_wipe_the_table():
    w = World()
    w.round()
    w.rows.clear()
    w.book.check()
    assert w.mac() == "a4:bb:cc:00:00:01"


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
