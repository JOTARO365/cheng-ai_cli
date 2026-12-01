#!/usr/bin/env bash
# scripts/db/restore_rehearsal.sh
# Restore rehearsal: restores a backup to a temporary DB to verify it is usable.
# WHY rehearse: backup is useless if restore fails; test before an incident.
#
# Usage: bash scripts/db/restore_rehearsal.sh /path/to/backup.sql.gz
#   Creates: cheng_restore_test (dropped after success)
#   Timing logged to stdout for MEASUREMENTS.md M-8 record.

set -euo pipefail

BACKUP_FILE="${1:?Usage: restore_rehearsal.sh /path/to/cheng_TIMESTAMP.sql.gz}"
CONTAINER="cheng_pg"
TEST_DB="cheng_restore_test"

SECRETS_DIR="$(cd "$(dirname "$0")/../../deploy/db/secrets" && pwd)"
SU_PW_FILE="$SECRETS_DIR/pg_superuser_password"

if [[ ! -f "$SU_PW_FILE" ]]; then
  echo "ERROR: $SU_PW_FILE not found."
  exit 1
fi

if [[ ! -f "$BACKUP_FILE" ]]; then
  echo "ERROR: Backup file not found: $BACKUP_FILE"
  exit 1
fi

SU_PW=$(< "$SU_PW_FILE")

echo "=== Restore rehearsal ==="
echo "Source: $BACKUP_FILE"
echo "Target: $TEST_DB (will be created then dropped)"

# Drop test DB if it exists from a previous rehearsal.
docker exec -e "PGPASSWORD=${SU_PW}" "$CONTAINER" \
  psql -U postgres -c "DROP DATABASE IF EXISTS ${TEST_DB};" > /dev/null

# Create a fresh empty DB for restore.
docker exec -e "PGPASSWORD=${SU_PW}" "$CONTAINER" \
  psql -U postgres -c "CREATE DATABASE ${TEST_DB};"

echo "Restoring..."
START_TIME=$(date +%s)

# Decompress backup on host, pipe to pg_restore running inside container.
# WHY this order: backup was created with pg_dump -Fc (custom format); pg_restore
# handles it; piping avoids creating a temp file inside the container.
gunzip -c "$BACKUP_FILE" | docker exec -i -e "PGPASSWORD=${SU_PW}" "$CONTAINER" \
  pg_restore -U postgres -d "$TEST_DB" --no-privileges --no-owner

END_TIME=$(date +%s)
DURATION=$((END_TIME - START_TIME))

# Spot-check: count tables in restored DB.
TABLE_COUNT=$(docker exec -e "PGPASSWORD=${SU_PW}" "$CONTAINER" \
  psql -U postgres -d "$TEST_DB" -t \
  -c "SELECT count(*) FROM pg_tables WHERE schemaname = 'public';" | tr -d ' ')

echo "Restore complete in ${DURATION}s. Tables in restored DB: $TABLE_COUNT"
echo ""
echo "MEASUREMENT (for MEASUREMENTS.md M-8):"
echo "  restore_duration=${DURATION}s  table_count=${TABLE_COUNT}"

# Clean up test DB.
docker exec -e "PGPASSWORD=${SU_PW}" "$CONTAINER" \
  psql -U postgres -c "DROP DATABASE IF EXISTS ${TEST_DB};" > /dev/null

echo "Test DB dropped. Rehearsal complete."
