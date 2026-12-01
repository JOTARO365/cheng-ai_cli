#!/usr/bin/env bash
# scripts/db/generate_passwords.sh
# Generate random passwords for all cheng_pg roles.
# Run from WSL with the repo root as working directory.
#
# WHY bash/WSL: chmod 0600 requires POSIX permissions unavailable on Windows NTFS.
# Output: deploy/db/secrets/<role>_password (one file per role, 0600, dev-owned).
# T-74 will chown each file to its matching OS user.
# NEVER prints passwords to stdout/stderr/logs.

set -euo pipefail

SECRETS_DIR="$(cd "$(dirname "$0")/../../deploy/db/secrets" && pwd)"
mkdir -p "$SECRETS_DIR"

# Generate a 32-byte (43-char base64url) random password for each role.
# Using /dev/urandom + base64 + tr to get printable alphanumeric-only passwords.
# WHY alphanumeric only: avoids shell quoting issues in ALTER ROLE SQL.
generate_pw() {
  head -c 32 /dev/urandom | base64 | tr -d '/+=' | head -c 40
}

# List of roles that need their own password file.
# 'netops' is intentionally omitted (future role, A-69, not created in this round).
ROLES=(
  pg_superuser
  fm_control
  fm_exec_accounts
  fm_exec_workspace
  fm_exec_notify
  fm_exec_probe
  fm_audit_writer
  fm_analyst_ro
  fm_migrator
  fm_dept_it
  fm_dept_management
  fm_dept_sales
  fm_dept_accounting
  fm_dept_purchasing
  fm_dept_hr
  fm_dept_production
)

for role in "${ROLES[@]}"; do
  pw_file="$SECRETS_DIR/${role}_password"
  if [[ -f "$pw_file" ]]; then
    echo "[SKIP] $pw_file already exists (delete manually to regenerate)"
    continue
  fi
  # Write password silently — no echo, no tee, file not visible in process list.
  generate_pw > "$pw_file"
  chmod 0600 "$pw_file"
  echo "[OK]   $pw_file created (0600)"
done

echo ""
echo "Done. Secrets in: $SECRETS_DIR"
echo "Next: docker compose -f deploy/db/docker-compose.yml up -d"
echo "Then: bash scripts/db/setup_roles.sh"
