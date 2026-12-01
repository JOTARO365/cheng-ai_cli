#!/bin/bash
# deploy/db/initdb/01_configure_hba.sh
# Install strict pg_hba.conf after database initialization.
#
# WHY this approach: PostgreSQL's Docker entrypoint uses local socket (trust)
# during first initialization to create the database and user. Mounting a strict
# pg_hba.conf (no trust, no local socket) as the ACTIVE config during initdb
# breaks initialization. This script runs AFTER initdb completes, replacing
# pg_hba.conf with our strict version before postgres restarts for normal use.
#
# After this script runs, the strict pg_hba.conf (scram-sha-256 only) is active.

set -euo pipefail

STRICT_HBA="/etc/postgresql/pg_hba_strict.conf"

if [[ ! -f "$STRICT_HBA" ]]; then
  echo "ERROR: $STRICT_HBA not found. Check docker-compose volume mounts."
  exit 1
fi

cp "$STRICT_HBA" "$PGDATA/pg_hba.conf"
echo "pg_hba.conf replaced with strict scram-sha-256 config (no trust, no local socket)."
