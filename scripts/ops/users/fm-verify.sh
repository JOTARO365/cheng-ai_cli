#!/usr/bin/env bash
# fm-verify.sh — verify fm-claude lane isolation
# Run as root inside WSL Ubuntu: sudo bash fm-verify.sh
# Checks:
#   1. User fm-claude exists
#   2. Password is locked (no login)
#   3. Not in sudo or docker groups
#   4. Cannot read /mnt/d/claude_workspace (after wsl_mount_lockdown.sh + wsl --shutdown)
#   5. Cannot read deploy/db/secrets (relative to repo root on /mnt/d)
set -euo pipefail

LANE_USER="fm-claude"
PASS=0
FAIL=0

check() {
    local label="$1"
    local result="$2"  # "PASS" or "FAIL: <reason>"
    if [[ "$result" == "PASS" ]]; then
        echo "  [PASS] $label"
        ((PASS++)) || true
    else
        echo "  [FAIL] $label — ${result#FAIL: }"
        ((FAIL++)) || true
    fi
}

echo "=== fm-verify.sh — CHENG FM Claude lane isolation ==="
echo ""

# ── 1. User exists ────────────────────────────────────────────────────────────
if id "$LANE_USER" &>/dev/null; then
    check "user $LANE_USER exists" "PASS"
else
    check "user $LANE_USER exists" "FAIL: user not found — run provision_claude_lane.sh"
fi

# ── 2. Password locked ────────────────────────────────────────────────────────
if id "$LANE_USER" &>/dev/null; then
    lock_status=$(passwd -S "$LANE_USER" 2>/dev/null | awk '{print $2}')
    if [[ "$lock_status" == "L" ]]; then
        check "password is locked" "PASS"
    else
        check "password is locked" "FAIL: status=$lock_status (expected L)"
    fi
fi

# ── 3. Not in sudo group ──────────────────────────────────────────────────────
if id "$LANE_USER" &>/dev/null; then
    if groups "$LANE_USER" 2>/dev/null | grep -qw sudo; then
        check "not in sudo group" "FAIL: found in sudo group"
    else
        check "not in sudo group" "PASS"
    fi

    if groups "$LANE_USER" 2>/dev/null | grep -qw docker; then
        check "not in docker group" "FAIL: found in docker group"
    else
        check "not in docker group" "PASS"
    fi
fi

# ── 4. Cannot read /mnt/d/claude_workspace ───────────────────────────────────
# Only meaningful after wsl_mount_lockdown.sh + wsl --shutdown
if [[ -d "/mnt/d" ]]; then
    if su -s /bin/sh "$LANE_USER" -c "ls /mnt/d/claude_workspace/ > /dev/null 2>&1"; then
        check "cannot read /mnt/d/claude_workspace (requires lockdown + wsl --shutdown)" \
              "FAIL: fm-claude can read Windows workspace — run wsl_mount_lockdown.sh then wsl --shutdown"
    else
        check "cannot read /mnt/d/claude_workspace" "PASS"
    fi
else
    echo "  [SKIP] /mnt/d not mounted — skipping Windows path check"
fi

# ── 5. Cannot read deploy/db/secrets ─────────────────────────────────────────
# Try a few candidate paths where secrets might live
for secret_path in \
    "/mnt/d/claude_workspace/ai-agent-cli/deploy/db" \
    "/mnt/d/claude_workspace/ai-agent-cli/.env" \
    "/home/fm-core/.env" \
    "/run/secrets"
do
    if [[ -e "$secret_path" ]]; then
        if su -s /bin/sh "$LANE_USER" -c "ls '$secret_path' > /dev/null 2>&1"; then
            check "cannot read $secret_path" \
                  "FAIL: fm-claude can read $secret_path"
        else
            check "cannot read $secret_path" "PASS"
        fi
    fi
done

# ── 6. Wrapper installed ──────────────────────────────────────────────────────
WRAPPER="/usr/local/sbin/fm-lane-claude"
if [[ -x "$WRAPPER" ]]; then
    owner=$(stat -c '%U' "$WRAPPER")
    mode=$(stat -c '%a' "$WRAPPER")
    if [[ "$owner" == "root" && "$mode" == "755" ]]; then
        check "wrapper $WRAPPER is root:root 755" "PASS"
    else
        check "wrapper $WRAPPER is root:root 755" "FAIL: owner=$owner mode=$mode"
    fi
else
    check "wrapper $WRAPPER is executable" "FAIL: not found or not executable"
fi

# ── 7. Job directory owned by fm-claude 700 ───────────────────────────────────
JOB_DIR="/srv/fm/lanes/claude"
if [[ -d "$JOB_DIR" ]]; then
    jowner=$(stat -c '%U' "$JOB_DIR")
    jmode=$(stat -c '%a' "$JOB_DIR")
    if [[ "$jowner" == "$LANE_USER" && "$jmode" == "700" ]]; then
        check "job directory $JOB_DIR owned by fm-claude 700" "PASS"
    else
        check "job directory $JOB_DIR owned by fm-claude 700" "FAIL: owner=$jowner mode=$jmode"
    fi
else
    check "job directory $JOB_DIR exists" "FAIL: not found"
fi

echo ""
echo "=== Results: $PASS passed, $FAIL failed ==="
[[ $FAIL -eq 0 ]]
