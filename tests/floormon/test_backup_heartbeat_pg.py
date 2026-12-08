"""T-45 in a real PostgreSQL: the migration applies twice, reports survive a restart of the program, a repeat is one row, and the findings are the same as in memory.
Uses a scratch database it makes and drops (name ends in _scratch_test); skipped when no server accepts the superuser password."""
from __future__ import annotations

import os
import pathlib
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from floormon.backup.heartbeat import Heartbeats, Job
from floormon.backup.heartbeat_pg import PgHeartbeatStore
from floormon.store.migration_runner import for_database
from tests.floormon.pgsuper import password, usable

ROOT = pathlib.Path(__file__).resolve().parents[2]
PORT = int(os.getenv("FM_TEST_PG_PORT", "5432"))
SCRATCH = "t45_scratch_test"
pytestmark = pytest.mark.skipif(not usable(PORT), reason="no PostgreSQL where the superuser password works")


def test_the_history_survives_a_restart_and_a_repeat_is_one_row():
    base = dict(host="127.0.0.1", port=PORT, password=password())
    with psycopg.connect(dbname="postgres", user="postgres", autocommit=True, **base) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{SCRATCH}"')
    try:
        sql = for_database((ROOT / "floormon/store/migrations/202612080001_backup_heartbeat.sql").read_text(encoding="utf-8"), SCRATCH)
        with psycopg.connect(dbname=SCRATCH, user="postgres", autocommit=True, **base) as conn:
            conn.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fm_control') THEN CREATE ROLE fm_control; END IF; END $$")
            conn.execute(sql)
            conn.execute(sql)                                                    # idempotent
        pool = ConnectionPool(conninfo=psycopg.conninfo.make_conninfo(dbname=SCRATCH, user="postgres", **base), min_size=1, max_size=4, kwargs={"row_factory": dict_row}, open=True)
        store = PgHeartbeatStore(pool)
        assert store.ready()
        now = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
        jobs = [Job("files", timedelta(days=1), timedelta(hours=2))]
        hb = Heartbeats(jobs, clock=lambda: now, store=store)
        for n in range(4):
            hb.report("files", now - timedelta(days=n + 1, hours=-1), 1000, True)
        hb.report("files", now - timedelta(hours=1), 1000, True)
        hb.report("files", now - timedelta(hours=1), 1000, True)                 # a repeat
        hb.restore_test(now - timedelta(days=2), True)
        again = Heartbeats(jobs, clock=lambda: now, store=PgHeartbeatStore(pool))   # "restart": a new object, the same database
        assert again.findings(now) == hb.findings(now) == []
        with pool.connection() as conn:
            assert conn.execute("SELECT count(*) AS n FROM fm_backup_heartbeat").fetchone()["n"] == 5
        quiet = Heartbeats(jobs, clock=lambda: now + timedelta(days=3), store=PgHeartbeatStore(pool))
        assert {f["kind"] for f in quiet.findings(now + timedelta(days=3))} == {"late"}      # nothing reported for three days: the alert still fires after a restart
        pool.close()
    finally:
        with psycopg.connect(dbname="postgres", user="postgres", autocommit=True, **base) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')
