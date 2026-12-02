"""
tests/floormon/test_approvals_pg.py
-----------------------------------
The PostgreSQL store of the approvals (T-61) against a throw-away database that is created for the
test and dropped at the end: the migration twice, hash/expiry/reject, eight simultaneous uses (one
wins), the result history, and what the database itself refuses.  Skipped when the project's
database container is not reachable.  Nothing is written to the real database.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_approvals_pg.py -q
"""
from __future__ import annotations

import pathlib
import socket
import threading
from datetime import datetime, timedelta, timezone

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402
from psycopg_pool import ConnectionPool  # noqa: E402

from floormon.approvals.repo import PgRepo  # noqa: E402
from floormon.approvals.service import ApprovalError, Approvals  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
SECRET = ROOT / "deploy" / "db" / "secrets" / "pg_superuser_password"
SCRATCH = "t61_scratch_test"


def _reachable() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 5434), timeout=1):
            return SECRET.is_file()
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not _reachable(), reason="the database container is not reachable")


def test_the_postgres_store_does_what_the_memory_one_does():
    pw = SECRET.read_text().splitlines()[0].strip()
    base = dict(host="127.0.0.1", port=5434, password=pw)

    def admin():
        return psycopg.connect(dbname="postgres", user="postgres", autocommit=True, **base)

    with admin() as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{SCRATCH}"')
    try:
        sql = (ROOT / "floormon/store/migrations/202612020001_approvals.sql").read_text(encoding="utf-8")
        with psycopg.connect(dbname=SCRATCH, user="postgres", autocommit=True, **base) as conn:
            conn.execute(sql)
            conn.execute(sql)                       # idempotent: a second run must change nothing and not fail
        print("migration: applied twice without error")

        pool = ConnectionPool(conninfo=psycopg.conninfo.make_conninfo(dbname=SCRATCH, user="postgres", **base),
                              min_size=1, max_size=10, kwargs={"row_factory": dict_row}, open=True)
        repo = PgRepo(pool)
        assert repo.ready()
        now = datetime.now(timezone.utc)
        approvals = Approvals(repo, clock=lambda: datetime.now(timezone.utc))
        ok = []

        def check(name, cond):
            ok.append(bool(cond))
            print(("PASS " if cond else "FAIL ") + name)

        made = approvals.request(requester_sub="mint", requester_kind="human", requester_role="it_staff",
                                 action_type="accounts.create",
                                 args={"account": "new.user", "role": "dept_member", "dept": "accounting"})
        check("insert and read back (hash, risk, expiry)", made["risk"] == "R3" and len(made["args_hash"]) == 64
              and made["expires"] > made["created"] and made["used_ts"] is None and made["approvers"] == [])
        try:
            approvals.approve(made["approval_id"], approver_sub="x", approver_role="it_admin", seen_hash="0" * 64)
            check("a wrong hash is refused", False)
        except ApprovalError as err:
            check("a wrong hash is refused", err.code == "hash_mismatch")
        r = approvals.approve(made["approval_id"], approver_sub="sam", approver_role="it_admin", seen_hash=made["args_hash"])
        check("approver appended (jsonb)", r["enough"] is True and repo.get(made["approval_id"])["approvers"][0]["sub"] == "sam")
        try:
            approvals.approve(made["approval_id"], approver_sub="sam", approver_role="it_admin", seen_hash=made["args_hash"])
            check("the same approver cannot be added twice", False)
        except ApprovalError as err:
            check("the same approver cannot be added twice", err.code == "closed")

        args = {"account": "new.user", "role": "dept_member", "dept": "accounting"}
        won, lost = [], []
        gate = threading.Barrier(8)

        def go():
            gate.wait()
            try:
                approvals.consume(made["approval_id"], args)
                won.append(1)
            except ApprovalError as err:
                lost.append(err.code)

        threads = [threading.Thread(target=go) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        check("8 simultaneous uses: exactly one wins", len(won) == 1 and lost == ["already_used"] * 7)
        check("one 'executing' row only", [x["state"] for x in repo.results(made["approval_id"])] == ["executing"])
        approvals.finish(made["approval_id"], "done", "ok")
        check("result history in order", [x["state"] for x in repo.results(made["approval_id"])] == ["executing", "done"])

        old = Approvals(repo, clock=lambda: now - timedelta(hours=2), ttl=60)
        stale = old.request(requester_sub="mint", requester_kind="human", requester_role="it_staff",
                            action_type="accounts.unlock", args={"account": "mint"})
        try:
            approvals.approve(stale["approval_id"], approver_sub="sam", approver_role="it_admin",
                              seen_hash=stale["args_hash"], step_up_at=datetime.now(timezone.utc))
            check("an expired approval is refused", False)
        except ApprovalError as err:
            check("an expired approval is refused", err.code == "expired")
        check("rate counter reads the table", repo.count_since("mint", "R2", now - timedelta(hours=3)) == 1)
        r2 = approvals.request(requester_sub="mint", requester_kind="human", requester_role="it_staff",
                               action_type="accounts.unlock", args={"account": "x"})
        approvals.reject(r2["approval_id"], by="sam", role="it_admin")
        try:
            approvals.approve(r2["approval_id"], approver_sub="sam", approver_role="it_admin",
                              seen_hash=r2["args_hash"], step_up_at=datetime.now(timezone.utc))
            check("a rejected approval cannot be approved", False)
        except ApprovalError as err:
            check("a rejected approval cannot be approved", err.code == "closed")

        # What the database itself forbids (the CHECKs and the grants):
        with psycopg.connect(dbname=SCRATCH, user="postgres", autocommit=True, **base) as conn:
            for label, statement in (("bad risk", "UPDATE fm_approval SET risk='R9' WHERE approval_id=%s"),
                                     ("bad kind", "UPDATE fm_approval SET requester_kind='x' WHERE approval_id=%s"),
                                     ("bad hash", "UPDATE fm_approval SET args_hash='zz' WHERE approval_id=%s"),
                                     ("result state", None)):
                try:
                    if statement:
                        conn.execute(statement, (made["approval_id"],))
                    else:
                        conn.execute("INSERT INTO fm_approval_result (approval_id,state,ts) VALUES (%s,'weird',now())",
                                     (made["approval_id"],))
                    check(f"the database refuses: {label}", False)
                except psycopg.errors.CheckViolation:
                    check(f"the database refuses: {label}", True)
        pool.close()
        assert all(ok), "a check failed (see the PASS/FAIL lines above)"
    finally:
        with admin() as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')
