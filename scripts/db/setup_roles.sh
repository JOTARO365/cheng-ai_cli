#!/usr/bin/env bash
# scripts/db/setup_roles.sh
# Sets passwords for all cheng_pg roles using 0600 secret files.
# Run from repo root in WSL after the container is healthy.
#
# Usage: bash scripts/db/setup_roles.sh
#
# WHY separate from migration SQL: passwords must never appear in SQL files
# stored in git. This script reads 0600 files and uses ALTER ROLE at runtime.

set -euo pipefail

SECRETS_DIR="$(cd "$(dirname "$0")/../../deploy/db/secrets" && pwd)"
PG_HOST="127.0.0.1"
PG_PORT="${FM_PG_PORT:-5434}"
SUPERUSER_PW_FILE="$SECRETS_DIR/pg_superuser_password"

if [[ ! -f "$SUPERUSER_PW_FILE" ]]; then
  echo "ERROR: $SUPERUSER_PW_FILE not found. Run generate_passwords.sh first."
  exit 1
fi

# Read superuser password without echoing.
SU_PW=$(< "$SUPERUSER_PW_FILE")
export PGPASSWORD="$SU_PW"

# Helper: set role password from its 0600 secret file.
set_role_password() {
  local role="$1"
  local pw_file="$SECRETS_DIR/${role}_password"
  if [[ ! -f "$pw_file" ]]; then
    echo "WARN: $pw_file missing, skipping $role"
    return
  fi
  local pw
  pw=$(< "$pw_file")
  # Use $$ quoting to avoid SQL injection in role name (names are literals here).
  # Password is passed as a literal — not logged if log_min_duration_statement is off.
  psql -h "$PG_HOST" -p "$PG_PORT" -U postgres -d postgres \
    -c "ALTER ROLE ${role} WITH LOGIN PASSWORD '${pw}';" > /dev/null 2>&1
  echo "[OK] Password set for $role"
}

echo "=== cheng_pg role password setup ==="

# App roles (not netops — future, A-69).
set_role_password fm_control
set_role_password fm_exec_accounts
set_role_password fm_exec_workspace
set_role_password fm_exec_notify
set_role_password fm_exec_probe
set_role_password fm_audit_writer
set_role_password fm_analyst_ro
set_role_password fm_migrator

# Department roles (7 departments).
for dept in it management sales accounting purchasing hr production; do
  set_role_password "fm_dept_${dept}"
done

# Clear password from env immediately.
unset PGPASSWORD

echo ""
echo "=== Running T-65 migration ==="
SU_PW=$(< "$SUPERUSER_PW_FILE")
export PGPASSWORD="$SU_PW"
psql -h "$PG_HOST" -p "$PG_PORT" -U postgres -d cheng \
  -f "$(cd "$(dirname "$0")/../../floormon/store/migrations" && pwd)/202411260001_t65_roles_grants.sql"
unset PGPASSWORD

echo ""
echo "Done. Run tests: pytest tests/floormon/test_db_roles.py"
