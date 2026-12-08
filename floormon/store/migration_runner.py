"""
floormon/store/migration_runner.py
Migration runner — Python implementation.  FX-56 source of truth.

The bash wrapper (scripts/db/run_migration.sh) delegates here when Python is
available.  Tests call this module directly because the bash script cannot run
on Windows in a standard pytest session.

Design contracts (AF §5.27 / A-57 / FX-56):
- Files are sorted lexicographically (YYYYMMDDNN_... prefix ensures order).
- Each migration file + its _fm_migration_log row are committed in ONE transaction.
  If the SQL fails the transaction is rolled back and the file is NOT recorded.
- Already-applied files with the same checksum are skipped (idempotent).
- Already-applied files with a DIFFERENT checksum raise MigrationTamperedError
  immediately; no further migrations are attempted.
- Filenames and checksums are always passed as psycopg parameters — never
  interpolated into SQL strings.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import pathlib
import sys
from typing import Optional


# ── Public exception types ────────────────────────────────────────────────────

class MigrationTamperedError(Exception):
    """Raised when a migration file's checksum differs from the applied checksum."""


class MigrationSQLError(Exception):
    """Raised when the migration SQL fails to execute (transaction rolled back)."""


# ── Internal helpers ──────────────────────────────────────────────────────────

_LOG_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS _fm_migration_log (
    filename   text        PRIMARY KEY,
    checksum   text        NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""

_MIGRATIONS_DEFAULT = pathlib.Path(__file__).parent / "migrations"


_OLD_NAME = re.compile(r"(?i)" + chr(92) + "bON" + chr(92) + "s+DATABASE" + chr(92) + "s+cheng" + chr(92) + "b")


def for_database(sql_text: str, dbname: str) -> str:
    """The first role migration was written when the database was still called cheng.  The file may not change (its checksum is logged), so the name is put in
    at the moment it runs: `ON DATABASE cheng` becomes `ON DATABASE "<the database it runs in>"`."""
    quoted = '"' + str(dbname).replace('"', '""') + '"'
    return _OLD_NAME.sub(lambda m: "ON DATABASE " + quoted, sql_text)


def _sha256_file(path: pathlib.Path) -> str:
    """Return the hex-encoded SHA-256 digest of a file's raw bytes.

    WHY bytes not text: sha256sum (the bash equivalent) hashes the raw bytes.
    Using the same input keeps checksums identical whether this runner or the
    bash wrapper computed them first.
    """
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ── Public API ────────────────────────────────────────────────────────────────

def ensure_log_table(dsn: str) -> None:
    """Create _fm_migration_log if it does not already exist.

    WHY autocommit=True: CREATE TABLE IF NOT EXISTS must be committed
    immediately so the table is visible to subsequent migration transactions.
    """
    import psycopg  # deferred so the module loads even without psycopg installed

    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(_LOG_TABLE_DDL)


def run_migrations(
    dsn: str,
    migrations_dir: pathlib.Path = _MIGRATIONS_DEFAULT,
    *,
    single_file: Optional[pathlib.Path] = None,
) -> list[str]:
    """Apply pending migration files in lexicographic order.

    Args:
        dsn:            psycopg3 connection string for the target database.
                        A superuser (or a role with CREATE TABLE + INSERT on
                        _fm_migration_log) is required.
        migrations_dir: Directory that contains *.sql files.  Ignored when
                        single_file is provided.
        single_file:    When set, apply only this one file.

    Returns:
        Filenames that were newly applied (empty list = all already applied).

    Raises:
        MigrationTamperedError: A previously-applied file's checksum changed.
        MigrationSQLError:      The migration SQL raised a database error.
                                The transaction was rolled back; the file is
                                NOT recorded in _fm_migration_log.
    """
    import psycopg  # deferred — same reason as above

    ensure_log_table(dsn)

    files: list[pathlib.Path] = (
        [single_file] if single_file is not None
        else sorted(migrations_dir.glob("*.sql"))
    )

    applied: list[str] = []

    for sql_path in files:
        filename = sql_path.name
        checksum = _sha256_file(sql_path)
        sql_text = sql_path.read_text(encoding="utf-8")

        # ── 1. Check whether this file is already in the log. ─────────────────
        # Short-lived autocommit connection — read-only, no state carried over.
        with psycopg.connect(dsn, autocommit=True) as chk:
            with chk.cursor() as cur:
                cur.execute(
                    "SELECT checksum FROM _fm_migration_log WHERE filename = %s",
                    (filename,),
                )
                row = cur.fetchone()

        if row is not None:
            stored = row[0]
            if stored != checksum:
                raise MigrationTamperedError(
                    f"Checksum mismatch for {filename!r}: "
                    f"applied={stored!r}, current={checksum!r}. "
                    "Migration files must not be modified after applying. Aborting."
                )
            # Same checksum → already applied; skip.
            continue

        # ── 2. Apply: SQL + log entry in ONE transaction. ─────────────────────
        # WHY one transaction: if the SQL succeeds but the log INSERT fails
        # (e.g. constraint violation), the rollback leaves the DB consistent and
        # the runner can retry safely.  If the SQL itself fails, the log entry is
        # never written, so the file will be retried on the next invocation.
        #
        # execute() without parameters uses psycopg's simple-query protocol
        # (PQexec), which supports multiple SQL statements in a single call.
        # The log INSERT uses the extended protocol with bound parameters so
        # the filename and checksum are never interpolated into the SQL text.
        try:
            with psycopg.connect(dsn) as apply_conn:
                # autocommit=False is the default → both statements share one tx.
                apply_conn.execute(for_database(sql_text, apply_conn.info.dbname))
                apply_conn.execute(
                    "INSERT INTO _fm_migration_log (filename, checksum)"
                    " VALUES (%s, %s)",
                    (filename, checksum),
                )
            # apply_conn.__exit__ commits here on clean exit.
        except psycopg.Error as exc:
            raise MigrationSQLError(
                f"SQL failed in {filename!r}: {exc}"
            ) from exc

        applied.append(filename)
        print(f"[DONE] {filename}", flush=True)

    return applied


# ── CLI entry point (called by the bash wrapper) ──────────────────────────────

def _main(argv: Optional[list[str]] = None) -> int:
    """Command-line interface for the migration runner.

    Usage (from the bash wrapper or directly):
        python -m floormon.store.migration_runner [options] [file ...]

    Passwords are read from a file or $PGPASSWORD; they are never printed.
    """
    p = argparse.ArgumentParser(
        description="Apply pending migrations to a PostgreSQL database.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    import os
    from floormon.envfile import load_dev_env
    from floormon.store.target import from_env
    load_dev_env()
    env_target = from_env()
    p.add_argument("--host", default=env_target.host)
    p.add_argument("--port", type=int, default=env_target.port)
    p.add_argument("--db", default=os.environ.get("FM_PG_DB", "vissanix_uat"))
    p.add_argument("--user", default="postgres")
    p.add_argument("--password-file",
                   default=None,
                   help="Path to a file whose first line is the password.")
    p.add_argument("--migrations-dir",
                   default=str(_MIGRATIONS_DEFAULT),
                   help="Directory containing *.sql files.")
    p.add_argument("files", nargs="*",
                   help="Specific migration files to run (default: all).")
    args = p.parse_args(argv)

    # Resolve password — never print it.
    password = os.environ.get("PGPASSWORD", "")
    if args.password_file:
        try:
            password = pathlib.Path(args.password_file).read_text().strip()
        except OSError as exc:
            print(f"ERROR: Cannot read password file: {exc}", file=sys.stderr)
            return 1

    dsn = (
        f"postgresql://{args.user}:{password}"
        f"@{args.host}:{args.port}/{args.db}"
    )
    migrations_dir = pathlib.Path(args.migrations_dir)

    try:
        if args.files:
            newly_applied: list[str] = []
            for fpath in args.files:
                newly_applied.extend(
                    run_migrations(dsn, migrations_dir,
                                   single_file=pathlib.Path(fpath))
                )
        else:
            newly_applied = run_migrations(dsn, migrations_dir)
    except MigrationTamperedError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except MigrationSQLError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        # Catch-all to avoid printing a traceback that may contain the DSN.
        print(f"ERROR: Unexpected error: {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 1

    if not newly_applied:
        print("No new migrations to apply.")
    print("Migration complete.")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
