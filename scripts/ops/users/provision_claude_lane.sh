#!/usr/bin/env bash
# provision_claude_lane.sh — idempotent setup for fm-claude lane isolation
# Run as root inside WSL Ubuntu: sudo bash provision_claude_lane.sh
# WHY: creates the fm-claude OS user with locked password and no login shell,
#      the job directory, and the fm-lane-claude wrapper — all with minimal
#      privileges so a compromised lane cannot reach the control-plane DB or sockets.
#
# Undone by: deprovision_claude_lane.sh
#
# TRIAL-GRADE ISOLATION NOTE:
#   Any process running as the same Windows user that launched WSL can call
#   `wsl -u root`. This is trial-grade only; full isolation requires a separate
#   Windows service account that cannot touch WSL at all.
set -euo pipefail

LANE_USER="fm-claude"
LANE_HOME="/home/fm-claude"
JOB_DIR="/srv/fm/lanes/claude"
WRAPPER="/usr/local/sbin/fm-lane-claude"
WRAPPER_SRC="$(dirname "$0")/../../../deploy/ops/fm-lane-claude"

# ── Resolve the wrapper source path relative to this script ──────────────────
# If running from a git checkout, the deploy/ wrapper is at a known location.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
WRAPPER_SRC_ABS="$REPO_ROOT/deploy/ops/fm-lane-claude"

# ── 1. Create user (idempotent) ──────────────────────────────────────────────
if id "$LANE_USER" &>/dev/null; then
    echo "[ok] user $LANE_USER already exists"
else
    useradd \
        --system \
        --no-create-home \
        --home-dir "$LANE_HOME" \
        --shell /usr/sbin/nologin \
        --comment "CHENG FM Claude lane (locked, no shell)" \
        "$LANE_USER"
    echo "[created] user $LANE_USER"
fi

# Lock password (idempotent — passwd -l is harmless if already locked)
passwd -l "$LANE_USER" &>/dev/null
echo "[ok] password locked for $LANE_USER"

# ── 2. Home directory (mode 700) ─────────────────────────────────────────────
mkdir -p "$LANE_HOME"
chown "$LANE_USER:$LANE_USER" "$LANE_HOME"
chmod 700 "$LANE_HOME"
echo "[ok] home directory $LANE_HOME mode 700"

# ── 3. Verify user is NOT in sudo or docker groups ───────────────────────────
for grp in sudo docker; do
    if groups "$LANE_USER" 2>/dev/null | grep -qw "$grp"; then
        echo "[ERROR] $LANE_USER is in the $grp group — removing"
        gpasswd -d "$LANE_USER" "$grp" || true
    fi
done
echo "[ok] $LANE_USER not in sudo/docker"

# ── 4. Job directory ─────────────────────────────────────────────────────────
mkdir -p "$JOB_DIR"
chown "$LANE_USER:$LANE_USER" "$JOB_DIR"
chmod 700 "$JOB_DIR"
echo "[ok] job directory $JOB_DIR mode 700"

# ── 5. Install wrapper ───────────────────────────────────────────────────────
if [[ ! -f "$WRAPPER_SRC_ABS" ]]; then
    echo "[ERROR] wrapper source not found: $WRAPPER_SRC_ABS"
    echo "        Make sure the repo is fully cloned and deploy/ops/fm-lane-claude exists."
    exit 1
fi

cp "$WRAPPER_SRC_ABS" "$WRAPPER"
chown root:root "$WRAPPER"
chmod 755 "$WRAPPER"
echo "[ok] wrapper installed at $WRAPPER (root:root 755)"

echo ""
echo "========================================"
echo " provision_claude_lane.sh DONE"
echo "========================================"
echo " Next steps (full commands: docs/CLAUDE_LANE.md section 8):"
echo "  1. Install the Claude CLI as fm-claude (native installer)"
echo "  2. As fm-claude, run: claude auth login   (you sign in yourself)"
echo "  3. Run wsl_mount_lockdown.sh, then wsl --shutdown from Windows"
echo "  4. Run fm-verify.sh to confirm isolation"
