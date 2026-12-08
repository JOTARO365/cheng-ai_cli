"""
tests/floormon/test_problem_pg.py
---------------------------------
T-99: problem records in a real PostgreSQL: the migration applies twice, a problem goes through its steps and
is read back unchanged, and two writers holding the same revision cannot both win.  Uses a scratch database it
makes and drops; needs a server where the superuser password in deploy/db/secrets works (FM_TEST_PG_PORT,
default 5434); skipped otherwise.
"""
from __future__ import annotations

import os
import pathlib
import socket
import threading
from datetime import datetime, timezone

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from floormon.change.repo import Conflict
from floormon.problem.repo import PgRepo
from floormon.problem.service import Problems

ROOT = pathlib.Path(__file__).resolve().parents[2]
from tests.floormon.pgsuper import secret_file  # noqa: E402

SECRET = secret_file()
PORT = int(os.getenv("FM_TEST_PG_PORT", "5434"))
SCRATCH = "t99_scratch_test"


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
        sql = (ROOT / "floormon/store/migrations/202612050002_problems.sql").read_text(encoding="utf-8")
        with psycopg.connect(dbname=SCRATCH, user="postgres", autocommit=True, **base) as conn:
            conn.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fm_control') THEN CREATE ROLE fm_control; END IF; END $$")
            conn.execute(sql)
            conn.execute(sql)                                                  # idempotent
        pool = ConnectionPool(conninfo=psycopg.conninfo.make_conninfo(dbname=SCRATCH, user="postgres", **base), min_size=1, max_size=10,
                              kwargs={"row_factory": dict_row}, open=True)
        repo = PgRepo(pool)
        assert repo.ready()
        service = Problems(repo, clock=lambda: datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc))
        made = service.create(by="it1", role="it_staff", fields={"title": "Printer drops jobs", "description": "At noon every day.", "subject": "printer-9"})
        assert repo.get(made["problem_id"]) == service.get(made["problem_id"])
        service.investigate(made["problem_id"], by="it1", role="it_staff")
        assert [p["state"] for p in service.board()] == ["investigating"]
        stale = repo.get(made["problem_id"])
        wins, losses = [], []
        gate = threading.Barrier(6)

        def write():
            gate.wait()
            try:
                repo.update({**stale, "rev": stale["rev"] + 1, "state": "rejected", "updated": datetime.now(timezone.utc).isoformat()}, stale["rev"])
                wins.append(1)
            except Conflict:
                losses.append(1)

        threads = [threading.Thread(target=write) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert len(wins) == 1 and len(losses) == 5
        pool.close()
    finally:
        with psycopg.connect(dbname="postgres", user="postgres", autocommit=True, **base) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')
