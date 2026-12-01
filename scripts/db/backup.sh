#!/usr/bin/env bash
# scripts/db/backup.sh
# Backup cheng_pg to a timestamped file OUTSIDE the Docker volume.
# WHY outside volume: Docker Desktop VM disk can be lost on reinstall/update.
# Backup destination should be on the Windows host (/mnt/d/...) or a network share.
#
# Usage: bash scripts/db/backup.sh [/path/to/backup/dir]
#   Default backup dir: /mnt/d/cheng_backups/ (Windows D: drive via WSL)
#
# The backup file is created by pg_dump running INSIDE the container (via docker exec),
# then written to stdout and captured on the host — no mount needed.

set -euo pipefail

BACKUP_DIR="${1:-/mnt/d/cheng_backups}"
CONTAINER="cheng_pg"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
BACKUP_FILE="${BACKUP_DIR}/cheng_${TIMESTAMP}.sql.gz"

SECRETS_DIR="$(cd "$(dirname "$0")/../../deploy/db/secrets" && pwd)"
SU_PW_FILE="$SECRETS_DIR/pg_superuser_password"

if [[ ! -f "$SU_PW_FILE" ]]; then
  echo "ERROR: $SU_PW_FILE not found."
  exit 1
fi

# Ensure container is running.
if ! docker inspect "$CONTAINER" > /dev/null 2>&1; then
  echo "ERROR: Container $CONTAINER not found."
  exit 1
fi

mkdir -p "$BACKUP_DIR"

# WHY docker exec + env PGPASSWORD inside container:
# pg_dump runs inside the container where the DB is local (127.0.0.1 in container = DB).
# Password passed via env inside the container exec — not visible in host process list.
SU_PW=$(< "$SU_PW_FILE")

echo "Starting backup of cheng -> $BACKUP_FILE"
START_TIME=$(date +%s)

# Run pg_dump inside the container, pipe to gzip on host, write to backup dir.
docker exec -e "PGPASSWORD=${SU_PW}" "$CONTAINER" \
  pg_dump -U postgres -d cheng --no-password -Fc | gzip > "$BACKUP_FILE"

END_TIME=$(date +%s)
DURATION=$((END_TIME - START_TIME))
FILE_SIZE=$(du -sh "$BACKUP_FILE" | awk '{print $1}')

echo "Backup complete: $BACKUP_FILE ($FILE_SIZE, ${DURATION}s)"
echo "MEASUREMENT: backup_duration=${DURATION}s backup_size=${FILE_SIZE}"
