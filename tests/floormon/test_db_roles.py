"""
tests/floormon/test_db_roles.py
T-65 acceptance tests: roles, grants, RLS, audit append-only, pg_trgm.
FX-51: file-permission tests for deploy/db/secrets/ (Windows/icacls).

Skip policy: all tests skip cleanly when cheng_pg is not reachable on
127.0.0.1:5432. This lets CI on machines without Docker pass.

Credentials: read from deploy/db/secrets/*.  T-74 will transfer file
ownership to OS users; until then, files are developer-owned (0600).
"""

import os
import pathlib
import subprocess
import sys
import psycopg
import psycopg.errors
import pytest

# ─── Fixtures ─────────────────────────────────────────────────────────────────

SECRETS_DIR = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "db" / "secrets"

PG_HOST = "127.0.0.1"
PG_PORT = 5432
PG_DB   = "vissanix_uat"


def _read_secret(role_name: str) -> str:
    """Read password file for a role. Returns empty string on missing file."""
    pw_file = SECRETS_DIR / f"{role_name}_password"
    if not pw_file.exists():
        return ""
    return pw_file.read_text().strip()


def _container_reachable() -> bool:
    """Return True if cheng_pg is accepting TCP connections on the expected port."""
    # WHY "pg_superuser" not "pg_superuser_password": _read_secret appends _password,
    # so the file looked up is pg_superuser_password (which is the actual filename).
    pw = _read_secret("pg_superuser")
    if not pw:
        return False
    try:
        conn = psycopg.connect(
            host=PG_HOST, port=PG_PORT, dbname=PG_DB,
            user="postgres", password=pw, connect_timeout=3
        )
        conn.close()
        return True
    except Exception:
        return False


SKIP_IF_NO_CONTAINER = pytest.mark.skipif(
    not _container_reachable(),
    reason="cheng_pg not running on 127.0.0.1:5432 — skipped (T-65 container required)"
)


@pytest.fixture(scope="module")
def su_conn():
    """Superuser connection; closed after the module's tests run."""
    pw = _read_secret("pg_superuser")
    conn = psycopg.connect(
        host=PG_HOST, port=PG_PORT, dbname=PG_DB,
        user="postgres", password=pw
    )
    conn.autocommit = True
    yield conn
    conn.close()


def _role_conn(role: str):
    """Open a connection as a specific fm_* role."""
    # _read_secret appends _password to the name, so pass role only (not role_password).
    pw = _read_secret(role)
    return psycopg.connect(
        host=PG_HOST, port=PG_PORT, dbname=PG_DB,
        user=role, password=pw
    )


# ─── Tests ────────────────────────────────────────────────────────────────────

# ─── FX-51: File-permission tests ─────────────────────────────────────────────

# Principals that must NOT appear in the DACL of any secrets file.
# These are the inherited entries that lock_secrets.ps1 must remove.
_FORBIDDEN_PRINCIPALS = frozenset({
    "NT AUTHORITY\\AUTHENTICATED USERS",
    "BUILTIN\\USERS",
})

# Principals allowed to appear (owner identity is verified separately).
_ALLOWED_PRINCIPAL_SUFFIXES = (
    "\\SYSTEM",
    "NT AUTHORITY\\SYSTEM",
    "\\ADMINISTRATORS",
    "BUILTIN\\ADMINISTRATORS",
)


def _not_allowed(entries: list[str]) -> list[str]:
    """ACEs of anyone other than the owner, SYSTEM and Administrators (FX-90b).

    WHY an allow-list: a deny-list of two names lets "Everyone" or another user's
    account through.  The owner is the account running the tests.
    """
    owner = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".upper()
    bad = []
    for entry in entries:
        principal = entry[: entry.find(":(")].strip().upper()
        if principal in _FORBIDDEN_PRINCIPALS or not (
                principal == owner or principal.endswith(_ALLOWED_PRINCIPAL_SUFFIXES)):
            bad.append(entry)
    return bad


def _icacls_entries(filepath: pathlib.Path) -> list[str]:
    """Return the list of raw 'PRINCIPAL:(FLAGS)' strings from icacls output.

    WHY: icacls prints the file path on the first line followed by the first ACE,
    then one ACE per line indented. We strip the path prefix and collect all ACEs.
    """
    result = subprocess.run(
        ["icacls", str(filepath)],
        capture_output=True, text=True, timeout=10,
    )
    if result.returncode != 0:
        raise RuntimeError(f"icacls failed on {filepath}: {result.stderr.strip()}")

    entries = []
    path_str = str(filepath)
    for line in result.stdout.splitlines():
        # Strip file path prefix on the first content line.
        if path_str.lower() in line.lower():
            line = line[line.lower().index(path_str.lower()) + len(path_str):].strip()
        else:
            line = line.strip()
        if not line or line.startswith("Successfully") or line.startswith("Failed"):
            continue
        # Each ACE is "PRINCIPAL:(FLAGS)", keep only lines containing ":("
        if ":(" in line:
            entries.append(line)
    return entries


@pytest.mark.skipif(
    sys.platform != "win32",
    reason=(
        "icacls ACL check is Windows-only (FX-51). "
        "On Linux/WSL ext4, chmod 0600 applies instead — handled in T-74."
    ),
)
def test_acl_check_flags_everyone_and_other_users(tmp_path):
    """FX-90b acceptance: the check fails when Everyone is given access to a file."""
    probe = tmp_path / "probe_password"
    probe.write_text("x", encoding="utf-8")
    subprocess.run(["icacls", str(probe), "/grant", "Everyone:(R)"], capture_output=True, check=True)
    assert any(e.upper().startswith("EVERYONE") for e in _not_allowed(_icacls_entries(probe)))


@pytest.mark.skipif(sys.platform != "win32", reason="icacls is Windows-only")
def test_secrets_acl_owner_only():
    """Files in deploy/db/secrets/ must not be accessible to BUILTIN\\Users or
    NT AUTHORITY\\Authenticated Users.

    WHY: Files live on NTFS and inherit the parent-folder ACL, which grants
    BUILTIN\\Users read access and Authenticated Users modify access.
    scripts\\db\\lock_secrets.ps1 must be run to remove those entries and
    restrict each file to owner + NT AUTHORITY\\SYSTEM + BUILTIN\\Administrators.

    If this test fails, run:
        powershell -File scripts\\db\\lock_secrets.ps1
    from the project root (D:\\claude_workspace\\ai-agent-cli).
    """
    secrets_files = sorted(SECRETS_DIR.glob("*_password"))
    if not secrets_files:
        pytest.skip(f"No password files found in {SECRETS_DIR} — skipping ACL check")

    violations: list[str] = []
    for f in secrets_files:
        try:
            entries = _icacls_entries(f)
        except RuntimeError as exc:
            violations.append(str(exc))
            continue
        violations += [f"  {f.name}: {entry}" for entry in _not_allowed(entries)]

    assert not violations, (
        "Files in deploy/db/secrets/ are accessible to non-owner principals.\n"
        "Run:  powershell -File scripts\\db\\lock_secrets.ps1\n"
        "Violations found:\n" + "\n".join(violations)
    )


# ─── T-65 DB tests ────────────────────────────────────────────────────────────

@SKIP_IF_NO_CONTAINER
def test_pg_hba_rejects_local_socket(su_conn):
    """pg_hba.conf has no local-socket rule with trust or scram.
    Local connections must be rejected (rule_number 1 = reject)."""
    with su_conn.cursor() as cur:
        cur.execute(
            "SELECT type, auth_method FROM pg_hba_file_rules WHERE type = 'local';"
        )
        rows = cur.fetchall()
    # Every 'local' rule must be 'reject'
    for conn_type, auth_method in rows:
        assert auth_method == "reject", (
            f"Local socket must be reject, got {auth_method}"
        )


@SKIP_IF_NO_CONTAINER
def test_no_trust_in_hba(su_conn):
    """No pg_hba.conf rule uses trust (AUDIT A-29)."""
    with su_conn.cursor() as cur:
        cur.execute(
            "SELECT line_number, type, auth_method FROM pg_hba_file_rules "
            "WHERE auth_method = 'trust';"
        )
        rows = cur.fetchall()
    assert rows == [], f"trust rules found in pg_hba.conf: {rows}"


@SKIP_IF_NO_CONTAINER
def test_all_fm_roles_exist(su_conn):
    """All 15 fm_* roles (excluding netops) exist in the database."""
    expected_roles = {
        "fm_control",
        "fm_exec_accounts", "fm_exec_workspace", "fm_exec_notify", "fm_exec_probe",
        "fm_audit_writer", "fm_analyst_ro", "fm_migrator",
        "fm_dept_it", "fm_dept_management", "fm_dept_sales", "fm_dept_accounting",
        "fm_dept_purchasing", "fm_dept_hr", "fm_dept_production",
    }
    with su_conn.cursor() as cur:
        cur.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE 'fm_%';")
        actual_roles = {row[0] for row in cur.fetchall()}
    missing = expected_roles - actual_roles
    assert not missing, f"Missing roles: {missing}"


@SKIP_IF_NO_CONTAINER
def test_netops_role_absent(su_conn):
    """netops role must NOT exist (future, A-69)."""
    with su_conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'netops';")
        assert cur.fetchone() is None, "netops role exists but should not"


@SKIP_IF_NO_CONTAINER
def test_pg_trgm_extension_present(su_conn):
    """pg_trgm extension is installed (required for Thai-aware text search, AF §5.26)."""
    with su_conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm';"
        )
        assert cur.fetchone() is not None, "pg_trgm extension not found"


@SKIP_IF_NO_CONTAINER
def test_audit_writer_insert_allowed():
    """fm_audit_writer can INSERT into fm_t65_test_audit."""
    conn = _role_conn("fm_audit_writer")
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO fm_t65_test_audit (actor, action) VALUES ('test', 'insert_check');"
            )
    finally:
        conn.close()


@SKIP_IF_NO_CONTAINER
def test_audit_writer_update_blocked():
    """fm_audit_writer cannot UPDATE fm_t65_test_audit (REVOKE + trigger, AUDIT A-62)."""
    conn = _role_conn("fm_audit_writer")
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cur.execute(
                    "UPDATE fm_t65_test_audit SET action = 'tamper' WHERE id = 1;"
                )
    finally:
        conn.rollback()
        conn.close()


@SKIP_IF_NO_CONTAINER
def test_audit_trigger_blocks_superuser_update(su_conn):
    """Trigger blocks UPDATE on fm_t65_test_audit even for superuser (defense-in-depth)."""
    # Insert a row first (as superuser)
    with su_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO fm_t65_test_audit (actor, action) VALUES ('su_test', 'trigger_check') RETURNING id;"
        )
        row_id = cur.fetchone()[0]

    # Now attempt UPDATE — should raise exception from trigger
    with pytest.raises(psycopg.errors.RaiseException) as exc_info:
        with su_conn.cursor() as cur:
            cur.execute(
                f"UPDATE fm_t65_test_audit SET action = 'tampered' WHERE id = {row_id};"
            )
    assert "append-only" in str(exc_info.value).lower()
    su_conn.rollback()


@SKIP_IF_NO_CONTAINER
def test_analyst_ro_view_only():
    """fm_analyst_ro can SELECT from fm_t65_test_summary view, not from base table."""
    conn = _role_conn("fm_analyst_ro")
    conn.autocommit = True
    try:
        # View: should succeed
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM fm_t65_test_summary;")

        # Base table: should be denied
        with conn.cursor() as cur:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cur.execute("SELECT * FROM fm_t65_test_source;")
    finally:
        conn.close()


@SKIP_IF_NO_CONTAINER
def test_rls_dept_isolation(su_conn):
    """fm_dept_it sees only its own rows; fm_dept_hr sees only hr rows (AUDIT A-48)."""
    # Insert rows for both departments as superuser
    with su_conn.cursor() as cur:
        cur.execute("DELETE FROM fm_t65_test_dept_data WHERE dept IN ('it', 'hr');")
        cur.execute(
            "INSERT INTO fm_t65_test_dept_data (dept, content) VALUES ('it', 'it_row'), ('hr', 'hr_row');"
        )

    # fm_dept_it should see only 'it' rows
    conn_it = _role_conn("fm_dept_it")
    conn_it.autocommit = True
    try:
        with conn_it.cursor() as cur:
            cur.execute("SELECT dept FROM fm_t65_test_dept_data;")
            depts = {row[0] for row in cur.fetchall()}
        assert depts == {"it"}, f"fm_dept_it saw unexpected depts: {depts}"
    finally:
        conn_it.close()

    # fm_dept_hr should see only 'hr' rows
    conn_hr = _role_conn("fm_dept_hr")
    conn_hr.autocommit = True
    try:
        with conn_hr.cursor() as cur:
            cur.execute("SELECT dept FROM fm_t65_test_dept_data;")
            depts = {row[0] for row in cur.fetchall()}
        assert depts == {"hr"}, f"fm_dept_hr saw unexpected depts: {depts}"
    finally:
        conn_hr.close()


@SKIP_IF_NO_CONTAINER
def test_rls_not_bypassable_via_guc(su_conn):
    """SET fm.dept = 'it' as fm_dept_hr does NOT grant cross-dept access.
    WHY: policy uses current_user, not GUC (AUDIT A-48, AF §5.26)."""
    with su_conn.cursor() as cur:
        cur.execute("DELETE FROM fm_t65_test_dept_data WHERE dept IN ('it', 'hr');")
        cur.execute(
            "INSERT INTO fm_t65_test_dept_data (dept, content) VALUES ('it', 'it_data'), ('hr', 'hr_data');"
        )

    conn_hr = _role_conn("fm_dept_hr")
    conn_hr.autocommit = True
    try:
        with conn_hr.cursor() as cur:
            # Attempt to spoof dept via GUC — must have no effect on RLS
            cur.execute("SET fm.dept = 'it';")
            cur.execute("SELECT dept FROM fm_t65_test_dept_data;")
            depts = {row[0] for row in cur.fetchall()}
        # Must still see only hr rows
        assert depts == {"hr"}, f"GUC bypass succeeded — RLS uses session var, not current_user: {depts}"
    finally:
        conn_hr.close()


@SKIP_IF_NO_CONTAINER
def test_fm_control_bypasses_rls(su_conn):
    """fm_control sees all departments (BYPASSRLS for IT dashboard, AF §5.26)."""
    with su_conn.cursor() as cur:
        cur.execute("DELETE FROM fm_t65_test_dept_data;")
        cur.execute(
            "INSERT INTO fm_t65_test_dept_data (dept, content) VALUES "
            "('it', 'x'), ('hr', 'y'), ('sales', 'z');"
        )

    conn_ctrl = _role_conn("fm_control")
    conn_ctrl.autocommit = True
    try:
        with conn_ctrl.cursor() as cur:
            cur.execute("SELECT dept FROM fm_t65_test_dept_data ORDER BY dept;")
            depts = [row[0] for row in cur.fetchall()]
        assert set(depts) == {"it", "hr", "sales"}, (
            f"fm_control should see all depts, got: {depts}"
        )
    finally:
        conn_ctrl.close()
