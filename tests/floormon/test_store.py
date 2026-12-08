"""
tests/floormon/test_store.py
T-02 acceptance tests: fm_status, fm_status_history, fm_incident, fm_lease,
fm_audit hash chain, migration idempotency, checksum tamper detection.

Requires:
  - PostgreSQL on 127.0.0.1:5432
  - psycopg[binary,pool] installed       (T-02 dependency)
  - FM_TEST_DSN set to superuser DSN     (see conftest or env)

Skip policy: all tests skip cleanly when cheng_pg is unreachable OR psycopg3
is not installed, so the test suite remains green on machines without Docker.

FM_TEST_DSN format:
    postgresql://postgres:<pw>@127.0.0.1:5432/vissanix_uat

Each test module run creates a temporary database (from template0), applies
the T-02 migration, runs tests, then drops the temp DB.

WHY template0 not template1: template1 may have locale settings or objects
that conflict; template0 is the clean baseline for new databases.
"""
from __future__ import annotations

import os
import pathlib
import uuid
from datetime import datetime, timezone

import pytest

SECRETS_DIR = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "db" / "secrets"
PG_HOST = "127.0.0.1"
PG_PORT = 5432
PG_DB   = "vissanix_uat"
UTC     = timezone.utc


# ─── Skip guards ──────────────────────────────────────────────────────────────

def _psycopg3_available() -> bool:
    try:
        import psycopg  # noqa: F401
        return True
    except ImportError:
        return False


def _read_secret(role_name: str) -> str:
    pw_file = SECRETS_DIR / f"{role_name}_password"
    if not pw_file.exists():
        return ""
    return pw_file.read_text().strip()


def _for(sql_text: str, dsn: str) -> str:
    """The first role migration names the old database: put in the name of the temp database the file runs in."""
    from psycopg.conninfo import conninfo_to_dict

    from floormon.store.migration_runner import for_database
    return for_database(sql_text, conninfo_to_dict(dsn)["dbname"])


def _container_reachable() -> bool:
    """True when the database on 127.0.0.1:5432 accepts the superuser password (tests/floormon/pgsuper.py; set FM_TEST_PG_SUPERUSER_FILE)."""
    from tests.floormon import pgsuper
    return pgsuper.usable(PG_PORT)


SKIP_NO_CONTAINER = pytest.mark.skipif(
    not _container_reachable(),
    reason="no PostgreSQL where the superuser password works (set FM_TEST_PG_SUPERUSER_FILE)",
)
SKIP_NO_PSYCOPG3 = pytest.mark.skipif(
    not _psycopg3_available(),
    reason="psycopg3 not installed — run: pip install 'psycopg[binary,pool]'",
)
SKIP = pytest.mark.skipif(
    not _container_reachable() or not _psycopg3_available(),
    reason="no PostgreSQL where the superuser password works, or psycopg3 missing",
)


# ─── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def test_db():
    """Create a temporary database, apply T-02 migration, yield DSN, drop it.

    Uses FM_TEST_DSN (superuser) or falls back to reading deploy/db/secrets.
    The temp DB is named fm_test_<short-uuid> so parallel runs don't collide.
    """
    if not _container_reachable():
        pytest.skip("no PostgreSQL where the superuser password works")
    if not _psycopg3_available():
        pytest.skip("psycopg3 not installed")

    import psycopg
    from psycopg.rows import dict_row

    su_pw = os.environ.get("FM_TEST_DSN", "")
    if not su_pw:
        from psycopg.conninfo import make_conninfo

        from tests.floormon import pgsuper
        base_dsn = make_conninfo(host=PG_HOST, port=PG_PORT, user="postgres", password=pgsuper.password(), dbname="postgres")
    else:
        base_dsn = su_pw

    db_name = f"fm_test_{uuid.uuid4().hex[:12]}"
    # Must use autocommit to run CREATE DATABASE outside a transaction.
    with psycopg.connect(base_dsn, autocommit=True, row_factory=dict_row) as admin:
        admin.execute(f"CREATE DATABASE {db_name} TEMPLATE template0 ENCODING 'UTF8'")

    # Build a DSN pointing at the temp DB (superuser for migrations).
    # Strip the trailing /cheng and replace with /db_name.
    from psycopg.conninfo import conninfo_to_dict, make_conninfo as _mk
    temp_dsn = _mk(**{**conninfo_to_dict(base_dsn), "dbname": db_name})

    # Apply T-02 (and T-65) migrations to the temp DB.
    migrations_dir = (
        pathlib.Path(__file__).resolve().parents[2]
        / "floormon" / "store" / "migrations"
    )
    with psycopg.connect(temp_dsn, autocommit=True, row_factory=dict_row) as mig:
        for sql_file in sorted(migrations_dir.glob("*.sql")):
            from floormon.store.migration_runner import for_database
            mig.execute(for_database(sql_file.read_text(encoding="utf-8"), db_name))

    yield temp_dsn

    # Teardown: drop the temp DB.
    with psycopg.connect(base_dsn, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {db_name}")


@pytest.fixture
def pg_store(test_db):
    """Return a live PgStore connected to the temp test DB."""
    from floormon.store.pg_store import PgStore
    store = PgStore.from_dsn(test_db)
    yield store
    store.close()


# ─── Migration idempotency ────────────────────────────────────────────────────

@SKIP
def test_migration_idempotent(test_db):
    """Running the T-02 migration a second time must not raise an error."""
    import psycopg
    migrations_dir = (
        pathlib.Path(__file__).resolve().parents[2]
        / "floormon" / "store" / "migrations"
    )
    with psycopg.connect(test_db, autocommit=True) as conn:
        for sql_file in sorted(migrations_dir.glob("*.sql")):
            # Must complete without raising; NOTICE-level messages are ignored.
            conn.execute(_for(sql_file.read_text(encoding="utf-8"), test_db))


# ─── Migration runner (FX-56) ─────────────────────────────────────────────────
# These tests exercise floormon.store.migration_runner against a TEMP database
# created from template0 (never the real 'cheng' DB).
# Source of truth: floormon/store/migration_runner.py (Python runner).
# The bash wrapper scripts/db/run_migration.sh delegates to this module.


@pytest.fixture(scope="function")
def empty_db():
    """Yield a DSN for a fresh empty temp DB; drop it on teardown.

    WHY function scope: each runner test needs a pristine DB with no migrations
    applied, so they cannot share a module-scoped fixture.
    """
    if not _container_reachable():
        pytest.skip("no PostgreSQL where the superuser password works")
    if not _psycopg3_available():
        pytest.skip("psycopg3 not installed")

    import psycopg

    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    from tests.floormon import pgsuper
    base_dsn = make_conninfo(host=PG_HOST, port=PG_PORT, user="postgres", password=pgsuper.password(), dbname="postgres")
    db_name = f"fm_test_{uuid.uuid4().hex[:12]}"

    with psycopg.connect(base_dsn, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {db_name} TEMPLATE template0 ENCODING 'UTF8'")

    temp_dsn = make_conninfo(**{**conninfo_to_dict(base_dsn), "dbname": db_name})
    yield temp_dsn

    with psycopg.connect(base_dsn, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {db_name}")


@SKIP
def test_runner_apply_twice_no_error(empty_db, tmp_path):
    """(a) Applying the same migration set twice skips on the second run, no error.

    FX-56 acceptance (a): run migration set, then run again → second call returns
    empty list (all skipped) without raising any exception.
    """
    from floormon.store.migration_runner import run_migrations

    (tmp_path / "000001_create.sql").write_text(
        "CREATE TABLE IF NOT EXISTS runner_test_a (id serial PRIMARY KEY);",
        encoding="utf-8",
    )

    first = run_migrations(empty_db, tmp_path)
    assert first == ["000001_create.sql"], "First run must apply the migration."

    second = run_migrations(empty_db, tmp_path)
    assert second == [], "Second run must skip (already applied) without error."


@SKIP
def test_runner_tampered_checksum_detected(empty_db, tmp_path):
    """(b) Editing a migration file after applying it raises MigrationTamperedError.

    FX-56 acceptance (b): copy of migration file is modified after apply →
    runner refuses and raises, non-zero exit (exception) returned.
    """
    from floormon.store.migration_runner import run_migrations, MigrationTamperedError

    sql_path = tmp_path / "000001_original.sql"
    sql_path.write_text(
        "CREATE TABLE IF NOT EXISTS runner_test_b (id serial PRIMARY KEY);",
        encoding="utf-8",
    )

    # Apply successfully.
    run_migrations(empty_db, tmp_path)

    # Tamper: append a comment to change the file's content (and thus its checksum).
    sql_path.write_text(
        sql_path.read_text(encoding="utf-8") + "\n-- tampered by test\n",
        encoding="utf-8",
    )

    # Runner must detect the mismatch and raise.
    with pytest.raises(MigrationTamperedError):
        run_migrations(empty_db, tmp_path)


@SKIP
def test_runner_failing_sql_not_recorded(empty_db, tmp_path):
    """(c) A migration with invalid SQL is NOT recorded in _fm_migration_log.

    FX-56 acceptance (c): when SQL execution fails, the transaction is rolled back
    and the migration filename is absent from _fm_migration_log.
    The preceding (good) migration's log entry must still be present.
    """
    import psycopg
    from floormon.store.migration_runner import run_migrations, MigrationSQLError

    (tmp_path / "000001_good.sql").write_text(
        "CREATE TABLE IF NOT EXISTS runner_test_c_good (id serial PRIMARY KEY);",
        encoding="utf-8",
    )
    (tmp_path / "000002_bad.sql").write_text(
        "THIS IS NOT VALID SQL AT ALL;",
        encoding="utf-8",
    )

    with pytest.raises(MigrationSQLError):
        run_migrations(empty_db, tmp_path)

    # Verify log state: good applied, bad absent.
    with psycopg.connect(empty_db) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT filename FROM _fm_migration_log ORDER BY filename")
            applied = {row[0] for row in cur.fetchall()}

    assert "000001_good.sql" in applied, "Good migration must be recorded."
    assert "000002_bad.sql" not in applied, "Failed migration must NOT be recorded."


# ─── fm_status ────────────────────────────────────────────────────────────────

@SKIP
def test_upsert_and_get_device_status(pg_store):
    """upsert_device_status followed by get_device_status returns the same values."""
    ts = datetime.now(UTC)
    pg_store.upsert_device_status("ap-test-01", "DOWN", ts, "ping timeout")
    result = pg_store.get_device_status("ap-test-01")
    assert result is not None
    assert result.device_id == "ap-test-01"
    assert result.status == "DOWN"
    assert result.detail == "ping timeout"


@SKIP
def test_upsert_device_status_overwrites(pg_store):
    """Second upsert updates status; fm_status has only one row per device."""
    ts = datetime.now(UTC)
    pg_store.upsert_device_status("sw-core", "WARN", ts, "high load")
    pg_store.upsert_device_status("sw-core", "OK", datetime.now(UTC), None)
    result = pg_store.get_device_status("sw-core")
    assert result is not None
    assert result.status == "OK"


@SKIP
def test_get_device_status_missing_returns_none(pg_store):
    """get_device_status returns None for an unknown device_id."""
    assert pg_store.get_device_status("nonexistent-device-99") is None


@SKIP
def test_list_device_statuses_returns_all_rows(pg_store):
    """list_device_statuses returns every upserted row ordered by device_id (FX-75).

    WHY this test: snapshot building calls list_device_statuses so a late-joining
    viewer sees current state.  PgStore had no such method before FX-75.
    """
    ts = datetime.now(UTC)
    pg_store.upsert_device_status("zz-last", "OK", ts, None)
    pg_store.upsert_device_status("aa-first", "DOWN", ts, "gone")
    pg_store.upsert_device_status("mm-middle", "WARN", ts, "slow")

    rows = pg_store.list_device_statuses()
    ids = [r.device_id for r in rows]

    # Must include all three upserted devices (may contain others from earlier tests).
    assert "aa-first" in ids
    assert "mm-middle" in ids
    assert "zz-last" in ids

    # Rows must be ordered by device_id.
    for a, b in zip(ids, ids[1:]):
        assert a <= b, f"not sorted: {a!r} > {b!r}"

    # Status values must round-trip.
    aa = next(r for r in rows if r.device_id == "aa-first")
    assert aa.status == "DOWN"
    assert aa.detail == "gone"


# ─── fm_incident ──────────────────────────────────────────────────────────────

@SKIP
def test_open_and_get_incident(pg_store):
    """open_incident returns a UUID; get_incident retrieves it."""
    inc_id = pg_store.open_incident(
        summary="Core switch DOWN",
        affected=["sw-core", "ap-meeting-1"],
        root_device_id="sw-core",
        probable_cause="Power failure",
    )
    assert isinstance(inc_id, uuid.UUID)

    incident = pg_store.get_incident(inc_id)
    assert incident is not None
    assert incident.status == "open"
    assert incident.summary == "Core switch DOWN"
    assert "sw-core" in incident.affected


@SKIP
def test_update_incident_to_acknowledged(pg_store):
    """update_incident sets status=acknowledged and stamps acknowledged_at."""
    inc_id = pg_store.open_incident(summary="Test incident", affected=["dev-1"])
    pg_store.update_incident(inc_id, status="acknowledged")
    incident = pg_store.get_incident(inc_id)
    assert incident is not None
    assert incident.status == "acknowledged"
    assert incident.acknowledged_at is not None


@SKIP
def test_update_incident_to_closed(pg_store):
    """update_incident sets status=closed and stamps closed_at."""
    inc_id = pg_store.open_incident(summary="Close me", affected=[])
    pg_store.update_incident(inc_id, status="closed")
    incident = pg_store.get_incident(inc_id)
    assert incident is not None
    assert incident.status == "closed"
    assert incident.closed_at is not None


@SKIP
def test_list_incidents_filters_by_status(pg_store):
    """list_incidents(status='open') returns only open incidents."""
    # Insert one open and one closed incident.
    id_open = pg_store.open_incident(summary="Open one", affected=[])
    id_closed = pg_store.open_incident(summary="Closed one", affected=[])
    pg_store.update_incident(id_closed, status="closed")

    open_ids = {i.incident_id for i in pg_store.list_incidents(status="open")}
    assert id_open in open_ids
    assert id_closed not in open_ids


# ─── fm_lease ─────────────────────────────────────────────────────────────────

@SKIP
def test_acquire_lease_first_holder(pg_store):
    """First acquire returns True."""
    resource = f"test-resource-{uuid.uuid4().hex[:8]}"
    assert pg_store.acquire_lease(resource, "holder-A", ttl_seconds=30) is True


@SKIP
def test_acquire_lease_same_holder_renews(pg_store):
    """Same holder can re-acquire (renew)."""
    resource = f"test-resource-{uuid.uuid4().hex[:8]}"
    pg_store.acquire_lease(resource, "holder-B", ttl_seconds=30)
    assert pg_store.acquire_lease(resource, "holder-B", ttl_seconds=30) is True


@SKIP
def test_acquire_lease_different_holder_blocked(pg_store):
    """Different holder cannot take a non-expired lease."""
    resource = f"test-resource-{uuid.uuid4().hex[:8]}"
    pg_store.acquire_lease(resource, "holder-C", ttl_seconds=60)
    assert pg_store.acquire_lease(resource, "holder-D", ttl_seconds=60) is False


@SKIP
def test_release_and_reacquire_lease(pg_store):
    """After release, another holder can acquire."""
    resource = f"test-resource-{uuid.uuid4().hex[:8]}"
    pg_store.acquire_lease(resource, "holder-E", ttl_seconds=60)
    pg_store.release_lease(resource, "holder-E")
    assert pg_store.acquire_lease(resource, "holder-F", ttl_seconds=60) is True


# ─── fm_audit hash chain ──────────────────────────────────────────────────────

@SKIP
def test_audit_write_produces_row(pg_store):
    """write_audit inserts a row in fm_audit."""
    pg_store.write_audit("test-actor", "test.action", {"key": "value"})
    # verify_audit_chain also confirms the row is readable.
    assert pg_store.verify_audit_chain(limit=5) is True


@SKIP
def test_audit_hash_chain_valid_after_multiple_writes(pg_store):
    """Hash chain remains valid after several consecutive writes."""
    for i in range(5):
        pg_store.write_audit("actor", f"action.{i}", {"seq": i})
    assert pg_store.verify_audit_chain(limit=20) is True


@SKIP
def test_audit_append_only_trigger_blocks_update(pg_store, test_db):
    """Trigger prevents UPDATE on fm_audit rows (defense-in-depth, AUDIT A-47)."""
    import psycopg
    pg_store.write_audit("actor", "append.check", None)

    with psycopg.connect(test_db) as conn:
        with pytest.raises(Exception) as exc_info:
            conn.execute("UPDATE fm_audit SET actor = 'tamper' WHERE id = (SELECT MAX(id) FROM fm_audit)")
            conn.commit()
    assert "append-only" in str(exc_info.value).lower()


# ─── Store protocol conformance ───────────────────────────────────────────────

@SKIP
def test_pg_store_satisfies_store_protocol(pg_store):
    """PgStore is a runtime instance of the Store Protocol."""
    from floormon.store.protocol import Store
    assert isinstance(pg_store, Store), (
        "PgStore does not satisfy the Store Protocol — check method signatures."
    )


# ─── Live server use: removed devices, later dates, restart recovery ──────────

@SKIP
def test_removed_device_status_is_hidden(pg_store):
    ts = datetime.now(UTC)
    pg_store.upsert_device_status("gone-1", "DOWN", ts, "x")
    pg_store.delete_device_status("gone-1")
    assert pg_store.get_device_status("gone-1") is None
    assert "gone-1" not in [r.device_id for r in pg_store.list_device_statuses()]
    pg_store.upsert_device_status("gone-1", "OK", ts, None)      # added again
    assert pg_store.get_device_status("gone-1").status == "OK"


@SKIP
def test_history_accepts_dates_after_the_monthly_partitions(pg_store, test_db):
    import psycopg
    later = datetime(2027, 3, 1, tzinfo=UTC)
    with psycopg.connect(test_db) as conn:
        conn.execute(
            "INSERT INTO fm_status_history (device_id, status, since, recorded_at)"
            " VALUES ('later-1', 'OK', %s, %s)", (later, later))
        where = conn.execute(
            "SELECT tableoid::regclass::text FROM fm_status_history WHERE device_id = 'later-1'"
        ).fetchone()[0]
    assert where == "fm_status_history_default"


@SKIP
def test_application_role_can_do_what_the_server_needs(test_db):
    """The server logs in as fm_control: every call it makes must be permitted."""
    from psycopg.conninfo import make_conninfo

    from floormon.store.pg_store import PgStore

    dsn = make_conninfo(test_db, user="fm_control", password=_read_secret("fm_control"))
    store = PgStore.from_dsn(dsn)
    try:
        store.wait_ready()
        now = datetime.now(UTC)
        store.upsert_device_status("role-1", "DOWN", now, "t")
        incident = store.open_incident("s", ["role-1"], "role-1", "probe_failure")
        assert store.get_incident(incident).affected == ["role-1"]
        assert incident in [i.incident_id for i in store.list_incidents(status="open")]
        store.update_incident(incident, status="closed")
        store.delete_device_status("role-1")
        assert store.get_incident(incident).status == "closed"
    finally:
        store.close()


@SKIP
def test_restart_recovery_with_postgres(pg_store):
    """One outage across a server restart stays one incident, then closes."""
    import asyncio

    from floormon.bus import Bus
    from floormon.probes.base import ProbeResult
    from floormon.runtime import CollectorRuntime

    down = {"pg-sw", "pg-pc"}

    class _Probe:
        def check(self, device_id):
            return ProbeResult(ok=device_id not in down, detail="t", ts=datetime.now(UTC))

    floor = {"devices": [{"id": "pg-sw", "room": "r1"}, {"id": "pg-pc", "room": "r2"}],
             "links": [{"from": "pg-sw", "to": "pg-pc"}]}

    def runtime():
        return CollectorRuntime(probe=_Probe(), device_ids=["pg-sw", "pg-pc"],
                                floor_data=floor, store=pg_store, bus=Bus())

    def mine():
        return [i.incident_id for i in pg_store.list_incidents(status="open")
                if "pg-sw" in i.affected]

    async def cycles(rt, count):
        for _ in range(count):
            await rt.run_once()

    async def scenario():
        first = runtime()
        first.restore()
        await cycles(first, 2)
        before = mine()
        assert len(before) == 1
        second = runtime()
        second.restore()
        await cycles(second, 3)
        assert mine() == before
        down.clear()
        await cycles(second, 1)
        assert mine() == []

    asyncio.run(scenario())



# ─── Outbox (e-mail alerts) ───────────────────────────────────────────────────

@SKIP
def test_outbox_as_the_server_role(test_db):
    """Add, retry and mark sent with only the rights the server's role has."""
    from floormon.store.pg_store import PgStore
    store = PgStore.from_dsn(_as_role(test_db, "fm_control"))
    kind = f"email-{uuid.uuid4().hex[:6]}"
    try:
        first = store.outbox_add(kind, {"root": "sw-core", "summary": "ล่ม"})
        second = store.outbox_add(kind, {"root": "pc-1"})
        rows = store.outbox_due(kind)
        assert [r["id"] for r in rows] == [first, second]
        assert rows[0]["payload"] == {"root": "sw-core", "summary": "ล่ม"}
        assert rows[0]["attempts"] == 0 and rows[0]["created_at"].tzinfo is not None
        store.outbox_retry([first], 600)
        assert [r["id"] for r in store.outbox_due(kind)] == [second]
        assert store.outbox_pending(kind) == 2
        store.outbox_mark_sent([first, second])
        assert store.outbox_pending(kind) == 0 and store.outbox_due(kind) == []
        store.outbox_mark_sent([])
        store.outbox_retry([], 1)
    finally:
        store.close()


# ─── Audit log as the server writes it (two roles) ───────────────────────────

def _as_role(dsn: str, role: str, extra: str = "") -> str:
    """The temp-database address (a key=value string) with the session role set; *extra* is more `-c` options in URL style, e.g. "%20-c%20x%3Dy"."""
    from urllib.parse import unquote
    return f"{dsn} options='-c role={role}{unquote(extra)}'"


@SKIP
def test_audit_with_the_server_roles(test_db):
    """The app role reads, the writer role inserts; the chain check passes."""
    from floormon.store.pg_store import PgStore
    zone = "%20-c%20timezone%3DAsia/Bangkok"        # hashes were made in UTC
    store = PgStore.from_dsn(_as_role(test_db, "fm_control", zone),
                             audit_dsn=_as_role(test_db, "fm_audit_writer"))
    try:
        for i in range(4):
            store.write_audit("somchai", f"incident_close{i}", {"target": "ล่ม", "n": i})
        newest = store.list_audit(2)
        assert [e.action for e in newest] == ["incident_close3", "incident_close2"]
        assert newest[0].detail == {"target": "ล่ม", "n": 3}
        assert newest[0].prev_hash == newest[1].row_hash
        assert store.verify_audit_chain(limit=2) is True      # window smaller than table
        assert store.verify_audit_chain(limit=1000) is True
    finally:
        store.close()


@SKIP
def test_audit_the_app_role_alone_cannot_insert(test_db):
    from floormon.store.pg_store import PgStore
    store = PgStore.from_dsn(_as_role(test_db, "fm_control"))
    try:
        with pytest.raises(Exception, match="permission denied"):
            store.write_audit("somchai", "x", None)
    finally:
        store.close()


@SKIP
def test_audit_concurrent_writes_keep_one_chain(test_db):
    import threading
    from floormon.store.pg_store import PgStore
    store = PgStore.from_dsn(_as_role(test_db, "fm_control"),
                             audit_dsn=_as_role(test_db, "fm_audit_writer"))
    try:
        threads = [threading.Thread(target=store.write_audit, args=("u", f"c{i}", {}))
                   for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert store.verify_audit_chain(limit=8) is True
    finally:
        store.close()


# ─── Accounts (fm_user, fm_session) ──────────────────────────────────────────

@SKIP
def test_accounts_as_the_server_role(test_db):
    """The whole sign-in cycle with only the rights the server's role has."""
    from floormon.accounts.pg_repo import PgRepo
    from floormon.accounts.service import AccountError, AccountService
    from floormon.store.pg_store import PgStore
    store = PgStore.from_dsn(_as_role(test_db, "fm_control"))
    password, other = "owner-test-pass-71", "another-test-pass-16"
    try:
        repo = PgRepo(store.pool)
        repo.check()
        accounts = AccountService(repo)
        owner = accounts.create_first_owner("boss", "เจ้าของ", password)
        accounts.create_user(owner, username="sam", name="Sam", role="it_staff",
                             dept="it", password=password)
        with pytest.raises(AccountError, match="username_taken"):
            accounts.create_user(owner, username="sam", name="Sam", role="it_staff",
                                 dept="it", password=password)
        token, user = accounts.login("sam", password)
        assert user["must_change"] is True and accounts.session(token)["name"] == "Sam"
        fresh = accounts.change_password(token, password, other)
        assert accounts.session(token) is None and accounts.session(fresh)
        second, _ = accounts.login("sam", other)
        repo.delete_user_sessions("sam", keep=repo.user_sessions("sam")[0]["token_hash"])
        assert len(repo.user_sessions("sam")) == 1
        accounts.update_user(owner, "sam", {"status": "disabled"})
        assert accounts.session(fresh) is None and accounts.session(second) is None
        assert [u["username"] for u in accounts.list_users()] == ["boss", "sam"]
        with pytest.raises(Exception, match="permission denied"):
            with store.pool.connection() as conn:
                conn.execute("DELETE FROM fm_user")
    finally:
        store.close()


@SKIP
@pytest.mark.parametrize("role", ["fm_analyst_ro", "fm_audit_writer", "fm_dept_it", "fm_exec_probe"])
def test_other_roles_cannot_read_accounts(test_db, role):
    import psycopg
    with psycopg.connect(_as_role(test_db, role)) as conn:
        for table in ("fm_user", "fm_session"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(f"SELECT * FROM {table}")
            conn.rollback()


@SKIP
def test_google_columns_as_the_server_role(test_db):
    from floormon.accounts.pg_repo import PgRepo
    from floormon.accounts.service import AccountError, AccountService
    from floormon.store.pg_store import PgStore
    store = PgStore.from_dsn(_as_role(test_db, "fm_control"))
    try:
        repo = PgRepo(store.pool)
        assert repo.google_ready is True
        accounts = AccountService(repo)
        actor = {"username": "test", "role": "owner"}
        tag = uuid.uuid4().hex[:8]
        address = f"g{tag}@gmail.com"
        accounts.create_user(actor, username=f"g{tag}", name="G", role="guest", dept="",
                             password="", email=address)
        with pytest.raises(AccountError, match="email_taken"):
            accounts.create_user(actor, username=f"h{tag}", name="H", role="guest", dept="",
                                 password="", email=address)
        claims = {"sub": f"sub-{tag}", "email": address, "email_verified": True}
        token, user = accounts.login_google(claims)
        assert user["google_linked"] and accounts.session(token)
        assert repo.find_user("google_sub", f"sub-{tag}")["username"] == f"g{tag}"
        accounts.create_user(actor, username=f"i{tag}", name="I", role="guest", dept="",
                             password="", email=f"i{tag}@gmail.com")
        with pytest.raises(AccountError, match="email_taken"):
            accounts.update_user(actor, f"i{tag}", {"email": address})
    finally:
        store.close()


@SKIP
def test_accounts_work_before_the_google_migration(empty_db):
    """A database with only the first accounts migration: passwords work, Google is off."""
    import psycopg
    from floormon.accounts.pg_repo import PgRepo
    from floormon.accounts.service import AccountError, AccountService
    from floormon.store.pg_store import PgStore
    folder = pathlib.Path(__file__).resolve().parents[2] / "floormon" / "store" / "migrations"
    with psycopg.connect(empty_db, autocommit=True) as conn:
        for path in sorted(folder.glob("*.sql")):
            if not path.name.startswith("202612010003"):
                conn.execute(_for(path.read_text(encoding="utf-8"), empty_db))
    store = PgStore.from_dsn(_as_role(empty_db, "fm_control"))
    try:
        repo = PgRepo(store.pool)
        repo.check()
        assert repo.google_ready is False and repo.find_user("email", "a@gmail.com") is None
        accounts = AccountService(repo)
        owner = accounts.create_first_owner("boss", "Boss", "owner-test-pass-71")
        assert owner["email"] == "" and accounts.login("boss", "owner-test-pass-71")
        with pytest.raises(AccountError, match="google_off"):
            accounts.set_email("boss", "boss@gmail.com")
        with psycopg.connect(empty_db, autocommit=True) as conn:
            conn.execute((folder / "202612010003_google_login.sql").read_text(encoding="utf-8"))
        assert repo.google_ready is True                  # noticed without a restart
        accounts.set_email("boss", "boss@gmail.com")
        assert accounts.list_users()[0]["email"] == "boss@gmail.com"
    finally:
        store.close()
