"""T-89/T-46 schema in a real PostgreSQL: applies twice, one identity per MAC, the checks refuse odd rows, the history table cannot be changed by the application role,
and an asset needs its device.  Uses a scratch database it makes and drops (name ends in _scratch_test); skipped when no server accepts the superuser password."""
from __future__ import annotations

import os
import pathlib

import psycopg
import pytest

from floormon.store.migration_runner import for_database
from tests.floormon.pgsuper import password, usable

ROOT = pathlib.Path(__file__).resolve().parents[2]
PORT = int(os.getenv("FM_TEST_PG_PORT", "5432"))
SCRATCH = "t89_scratch_test"
pytestmark = pytest.mark.skipif(not usable(PORT), reason="no PostgreSQL where the superuser password works")


def test_the_device_tables():
    base = dict(host="127.0.0.1", port=PORT, password=password())
    with psycopg.connect(dbname="postgres", user="postgres", autocommit=True, **base) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{SCRATCH}"')
    try:
        sql = for_database((ROOT / "floormon/store/migrations/202612080002_devices.sql").read_text(encoding="utf-8"), SCRATCH)
        with psycopg.connect(dbname=SCRATCH, user="postgres", autocommit=True, **base) as conn:
            conn.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fm_control') THEN CREATE ROLE fm_control; END IF; END $$")
            conn.execute(sql)
            conn.execute(sql)                                                          # idempotent

            def refused(statement: str, *params) -> bool:
                try:
                    conn.execute(statement, params)
                    return False
                except psycopg.errors.Error:
                    return True

            ins = "INSERT INTO fm_device (device_id, mac, kind) VALUES (%s, %s, %s)"
            conn.execute(ins, ("pc-1", "aa:bb:cc:00:00:01", "pc"))
            assert refused(ins, "pc-2", "aa:bb:cc:00:00:01", "pc")                    # one identity per MAC
            assert refused(ins, "pc-3", "AA:BB:CC:00:00:03", "pc")                    # upper case is not the stored form
            assert refused(ins, "pc-4", "not a mac", "pc") and refused(ins, "bad id!", None, "pc") and refused(ins, "pc-5", None, "PC 1")
            assert conn.execute("SELECT fails, oks, stale_told, lost_since FROM fm_device WHERE device_id = 'pc-1'").fetchone() == (0, 0, False, None)     # the checker's own memory
            assert conn.execute("SELECT ticket_on_move FROM fm_device WHERE device_id = 'pc-1'").fetchone()[0] is False      # no ticket on its own unless it was set
            assert refused("UPDATE fm_device SET fails = -1 WHERE device_id = 'pc-1'")
            conn.execute(ins, ("pc-6", None, "pc"))
            conn.execute(ins, ("pc-7", None, "pc"))                                   # devices with no MAC seen yet may be several
            assert refused("UPDATE fm_device SET state = 'exploded' WHERE device_id = 'pc-1'")
            assert conn.execute("SELECT ot FROM fm_device WHERE device_id = 'pc-1'").fetchone()[0] is False      # not OT unless said so
            assert refused("INSERT INTO fm_asset (device_id) VALUES ('nope')")           # an asset needs its device
            conn.execute("INSERT INTO fm_asset (device_id, source) VALUES ('pc-1', 'csv')")
            assert refused("INSERT INTO fm_asset (device_id, source) VALUES ('pc-6', 'telepathy')")
            conn.execute("INSERT INTO fm_device_event (device_id, kind, at) VALUES ('pc-1', 'lost', now())")
            assert refused("INSERT INTO fm_device_event (device_id, kind, at) VALUES ('pc-1', 'exploded', now())")
            assert refused("INSERT INTO fm_device_location (device_id, source, confidence, observed_ts) VALUES ('pc-1', 'device', 1.5, now())")
            # the application role: can read and add, can change a device, but can neither change nor delete history
            conn.execute("GRANT USAGE ON SCHEMA public TO fm_control")
            conn.execute("SET ROLE fm_control")
            conn.execute("UPDATE fm_device SET state = 'lost' WHERE device_id = 'pc-1'")
            conn.execute("INSERT INTO fm_device_event (device_id, kind, at) VALUES ('pc-1', 'found', now())")
            assert refused("UPDATE fm_device_event SET kind = 'resolved'")
            assert refused("DELETE FROM fm_device_event")
            assert refused("DELETE FROM fm_device WHERE device_id = 'pc-1'")
            conn.execute("RESET ROLE")
    finally:
        with psycopg.connect(dbname="postgres", user="postgres", autocommit=True, **base) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')
