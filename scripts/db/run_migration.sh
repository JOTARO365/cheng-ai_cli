#!/usr/bin/env bash
# scripts/db/run_migration.sh
# Thin bash wrapper around floormon.store.migration_runner (Python).
#
# Source of truth: floormon/store/migration_runner.py
# WHY delegate to Python: the Python runner uses parameterized queries (never
# string-interpolates filenames/checksums into SQL), applies each migration +
# its log entry in one transaction, and is directly testable on all platforms.
# The bash script cannot run on Windows in a standard pytest session.
#
# Usage (from the repo root, with .venv activated or $FM_PYTHON set):
#   bash scripts/db/run_migration.sh                # apply all pending
#   bash scripts/db/run_migration.sh migration.sql  # apply one file
#
# Environment overrides:
#   FM_PG_HOST   (default 127.0.0.1)
#   FM_PG_PORT   (default 5434)
#   FM_PG_DB     (default cheng)
#   FM_PYTHON    (default: python3; set to .venv/bin/python inside a venv)

set -euo pipefail

SECRETS_DIR="$(cd "$(dirname "$0")/../../deploy/db/secrets" && pwd)"
MIGRATIONS_DIR="$(cd "$(dirname "$0")/../../floormon/store/migrations" && pwd)"

PG_HOST="${FM_PG_HOST:-127.0.0.1}"
PG_PORT="${FM_PG_PORT:-5434}"
PG_DB="${FM_PG_DB:-cheng}"

SUPERUSER_PW_FILE="$SECRETS_DIR/pg_superuser_password"

if [[ ! -f "$SUPERUSER_PW_FILE" ]]; then
  echo "ERROR: $SUPERUSER_PW_FILE not found." >&2
  exit 1
fi

# Resolve Python interpreter: prefer the project venv if it exists alongside
# this script's repo root, then fall back to FM_PYTHON or python3.
REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
if [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
  PYTHON="$REPO_ROOT/.venv/bin/python"
elif [[ -x "$REPO_ROOT/.venv/Scripts/python.exe" ]]; then
  # Windows path exposed through WSL.
  PYTHON="$REPO_ROOT/.venv/Scripts/python.exe"
else
  PYTHON="${FM_PYTHON:-python3}"
fi

# Delegate all migration logic to the Python runner.
# Passwords are read from files inside Python; they are never printed to stdout.
exec "$PYTHON" -m floormon.store.migration_runner \
  --host    "$PG_HOST"              \
  --port    "$PG_PORT"              \
  --db      "$PG_DB"                \
  --user    postgres                \
  --password-file "$SUPERUSER_PW_FILE" \
  --migrations-dir "$MIGRATIONS_DIR" \
  ${@:+"$@"}
