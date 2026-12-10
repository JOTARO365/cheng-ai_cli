"""The relocation checker's memory in a real PostgreSQL (migration 202612080002): a scratch database made and dropped by the test (name ends in _scratch_test), the application role
fm_control only.  A lost device is still lost after a restart, a flag a person set is kept, the history is written, the history cannot be changed.  Skipped without a server."""
from __future__ import annotations

import os
import pathlib
from datetime import datetime, timezone

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from floormon.devices.relocation import Known
from floormon.devices.relocation.store import PgStore
from floormon.devices.relocation.tickets import MoveTickets
from floormon.devices.relocation.watcher import RelocationWatcher
from floormon.store.migration_runner import for_database
from tests.floormon.pgsuper import password, usable

ROOT = pathlib.Path(__file__).resolve().parents[2]
PORT = int(os.getenv("FM_TEST_PG_PORT", "5432"))
SCRATCH = "t90_scratch_test"
pytestmark = pytest.mark.skipif(not usable(PORT), reason="no PostgreSQL where the superuser password works")
T0 = datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc)


def test_the_checker_memory_survives_a_restart():
    base = dict(host="127.0.0.1", port=PORT, password=password())
    with psycopg.connect(dbname="postgres", user="postgres", autocommit=True, **base) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{SCRATCH}"')
    pool = None
    try:
        sql = for_database((ROOT / "floormon/store/migrations/202612080002_devices.sql").read_text(encoding="utf-8"), SCRATCH)
        extra = (ROOT / "floormon/store/migrations/202612100001_mac_and_rights.sql").read_text(encoding="utf-8")
        extra += (ROOT / "floormon/store/migrations/202612100002_ip_right.sql").read_text(encoding="utf-8")
        with psycopg.connect(dbname=SCRATCH, user="postgres", autocommit=True, **base) as conn:
            conn.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fm_control') THEN CREATE ROLE fm_control; END IF; END $$")
            conn.execute(sql)
            conn.execute(extra)
            conn.execute(extra)
        pool = ConnectionPool(conninfo=f"host=127.0.0.1 port={PORT} dbname={SCRATCH} user=postgres password={password()}", min_size=1, max_size=2, open=True,
                              kwargs={"row_factory": dict_row, "autocommit": True}, configure=lambda c: c.execute("SET ROLE fm_control"))
        store = PgStore(pool)
        assert store.ready()

        known = Known("pc-1", expected_ip="10.0.1.5", expected_room="room-a", state="lost", lost_since=T0, fails=3, last_seen_ip="10.0.1.5", last_seen_room="room-a")
        store.save(known, name="PC 1", kind="pc")
        store.save(known, name="PC 1", kind="pc")                                  # saving again is an update, not a second row
        with psycopg.connect(dbname=SCRATCH, user="postgres", autocommit=True, **base) as conn:
            conn.execute("UPDATE fm_device SET ot = true WHERE device_id = 'pc-1'")   # a person set this
        store.save(known, name="PC 1", kind="pc")
        back = store.load()["pc-1"]
        assert back.state == "lost" and back.lost_since == T0 and back.fails == 3 and back.expected_ip == "10.0.1.5" and back.expected_room == "room-a" and back.ot is True

        store.save(Known("pc-2", expected_ip="not an ip", fails=5000), name="x" * 500, kind="Bad Kind")       # odd values are cleaned, not stored raw
        odd = store.load()["pc-2"]
        assert odd.expected_ip == "" and odd.fails == 1000
        store.save(Known("bad id!"), name="", kind="pc")                           # an id the table refuses is skipped, no error
        assert "bad id!" not in store.load()

        assert store.set_mac("pc-1", "a4:bb:cc:00:00:01") is True and store.set_mac("pc-1", "a4:bb:cc:00:00:02") is False   # a MAC is kept once, by the first answer
        assert store.set_mac("pc-2", "a4:bb:cc:00:00:01") is False and store.set_mac("pc-2", "not a mac") is False       # one identity per MAC
        assert store.load()["pc-1"].mac == "a4:bb:cc:00:00:01"
        assert store.set_ot("pc-1", False) is True and store.set_ot("nobody", True) is False and store.flags()["pc-1"] is False
        assert store.set_ot("pc-1", False) is True
        assert store.confirm_mac("pc-1", "a4:bb:cc:00:00:09", "boss") is False and store.confirm_mac("pc-1", "a4:bb:cc:00:00:01", "boss") is True
        shown = {r["device_id"]: r for r in store.mac_rows()}["pc-1"]
        assert shown["confirmed_by"] == "boss" and shown["learned"] and shown["confirmed"]
        assert store.clear_mac("pc-1", "a4:bb:cc:00:00:01") is True and store.macs()["pc-1"] == "" and store.set_mac("pc-1", "a4:bb:cc:00:00:02") is True
        assert {r["device_id"]: r for r in store.mac_rows()}["pc-1"]["confirmed_by"] == ""
        store.set_grant("bob", True, "boss")
        store.set_grant("bob", True, "boss")
        assert store.granted() == {"bob": "boss"}
        store.set_grant("bob", False, "boss")
        assert store.granted() == {}
        # the address book writes through put/drop (a new row if needed; one identity per MAC; confirmed only when a person accepted)
        assert store.put_mac("pc-9", "a4:bb:cc:00:00:09", name="PC 9", kind="pc") is True and store.put_mac("pc-8", "a4:bb:cc:00:00:09", kind="pc") is False
        assert {r["device_id"]: r for r in store.mac_rows()}["pc-9"]["confirmed"] is None
        assert store.put_mac("pc-9", "a4:bb:cc:00:00:09", by="boss", kind="pc") is True
        row = {r["device_id"]: r for r in store.mac_rows()}["pc-9"]
        assert row["confirmed_by"] == "boss" and row["confirmed"] and row["learned"]
        store.drop_mac("pc-9")
        assert store.macs()["pc-9"] == "" and store.put_mac("pc-8", "a4:bb:cc:00:00:09", kind="pc") is True
        store.forget("pc-9")                                                       # taken off the plans: a blank row, no MAC, no OT
        assert store.macs()["pc-9"] == "" and store.load()["pc-9"].state == "normal" and store.flags()["pc-9"] is False                  # was never OT
        store.set_grant("bob", True, "boss", "ip.manage")                           # the second right (migration 202612100002), apart from the MAC one
        assert list(store.granted("ip.manage")) == ["bob"] and "bob" not in store.granted()
        store.set_grant("bob", False, "boss", "ip.manage")
        assert store.granted("ip.manage") == {}
        store.add_event("pc-1", {"kind": "lost", "why": "no_answer"}, T0)
        store.add_event("pc-1", {"kind": "not_a_kind"}, T0)                        # not in the history's list: skipped
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pool.connection() as conn:
                conn.execute("DELETE FROM fm_device_event")
        with pool.connection() as conn:
            assert [r["kind"] for r in conn.execute("SELECT kind FROM fm_device_event").fetchall()] == ["lost"]

        # a whole watcher on it: the server starts again and the device is still lost
        class Where:
            def current(self, device_id):
                return {"location_id": "room-a", "source": "device", "confidence": 1.0}
        rows = [{"id": "pc-1", "name": "PC 1", "kind": "pc", "ip": "10.0.1.5", "status": "OK"}]
        tickets = MoveTickets(lambda a, d: ({}, True), lambda: [], watched=lambda d: False, clock=lambda: T0)
        w = RelocationWatcher(lambda: rows, Where(), tickets, clock=lambda: T0, store=PgStore(pool))
        w.check()
        assert w.state_of("pc-1") == "lost"
    finally:
        if pool is not None:
            pool.close()
        with psycopg.connect(dbname="postgres", user="postgres", autocommit=True, **base) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')
