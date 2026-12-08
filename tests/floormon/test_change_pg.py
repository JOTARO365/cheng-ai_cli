"""
tests/floormon/test_change_pg.py
--------------------------------
T-98: the change records in a real PostgreSQL: the migration applies twice, a record is stored and read
back unchanged, and two writers holding the same revision cannot both win.  Uses a scratch database it
makes and drops.  Needs a server where the superuser password in deploy/db/secrets works (FM_TEST_PG_PORT,
default 5434, the separate cluster); skipped otherwise.
"""
from __future__ import annotations

import os
import pathlib
import socket
import threading
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from floormon.change.repo import Conflict, PgRepo
from floormon.change.service import Changes

ROOT = pathlib.Path(__file__).resolve().parents[2]
from tests.floormon.pgsuper import secret_file  # noqa: E402

SECRET = secret_file()
PORT = int(os.getenv("FM_TEST_PG_PORT", "5434"))
SCRATCH = "t98_scratch_test"


def _usable() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=1):
            pass
        psycopg.connect(host="127.0.0.1", port=PORT, dbname="postgres", user="postgres",
                        password=SECRET.read_text().strip(), connect_timeout=3).close()
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(not _usable(), reason="no PostgreSQL where the superuser password works")


def test_the_migration_and_the_records_work_in_postgres():
    base = dict(host="127.0.0.1", port=PORT, password=SECRET.read_text().strip())
    with psycopg.connect(dbname="postgres", user="postgres", autocommit=True, **base) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{SCRATCH}"')
    try:
        sql = (ROOT / "floormon/store/migrations/202612050001_changes.sql").read_text(encoding="utf-8")
        with psycopg.connect(dbname=SCRATCH, user="postgres", autocommit=True, **base) as conn:
            conn.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fm_control') THEN CREATE ROLE fm_control; END IF; END $$")
            conn.execute(sql)
            conn.execute(sql)                                                  # idempotent
        pool = ConnectionPool(conninfo=psycopg.conninfo.make_conninfo(dbname=SCRATCH, user="postgres", **base), min_size=1, max_size=10,
                              kwargs={"row_factory": dict_row}, open=True)
        repo = PgRepo(pool)
        assert repo.ready()
        start = datetime(2026, 12, 7, 16, 0, tzinfo=timezone.utc)
        service = Changes(repo, clock=lambda: datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc))
        doc = service.create(by="it1", role="it_staff", fields={
            "title": "Replace the switch", "description": "Swap it.", "impact": "low", "touches": ["device"], "affected": ["switch-1"],
            "reversible": True, "planned_start": start.isoformat(), "planned_end": (start + timedelta(hours=2)).isoformat()})
        assert repo.get(doc["change_id"]) == service.get(doc["change_id"]) and repo.get(doc["change_id"])["data"]["title"] == "Replace the switch"
        service.submit(doc["change_id"], by="it1", role="it_staff")
        assert service.approve(doc["change_id"], by="admin1", role="it_admin",
                               seen_hash=service.get(doc["change_id"])["plan_hash"])["state"] == "approved"
        assert [c["state"] for c in service.board()] == ["approved"]
        stale = repo.get(doc["change_id"])
        wins, losses = [], []
        gate = threading.Barrier(6)

        def write():
            gate.wait()
            mine = {**stale, "rev": stale["rev"] + 1, "state": "cancelled", "updated": datetime.now(timezone.utc).isoformat()}
            try:
                repo.update(mine, stale["rev"])
                wins.append(1)
            except Conflict:
                losses.append(1)

        threads = [threading.Thread(target=write) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert len(wins) == 1 and len(losses) == 5                              # six writers with the same revision: one wins
        pool.close()
    finally:
        with psycopg.connect(dbname="postgres", user="postgres", autocommit=True, **base) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')
