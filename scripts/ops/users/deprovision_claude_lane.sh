#!/usr/bin/env bash
# deprovision_claude_lane.sh — undo provision_claude_lane.sh
# Run as root inside WSL Ubuntu: sudo bash deprovision_claude_lane.sh
# WHY: clean removal of the lane so the system returns to a known state.
#      Does NOT remove wsl.conf changes — revert those with wsl_mount_lockdown.sh
#      and wsl --shutdown.
set -euo pipefail

LANE_USER="fm-claude"
LANE_HOME="/home/fm-claude"
JOB_DIR="/srv/fm/lanes/claude"
WRAPPER="/usr/local/sbin/fm-lane-claude"

echo "Deprovisioning CHENG FM Claude lane..."

# ── 1. Remove wrapper ────────────────────────────────────────────────────────
if [[ -f "$WRAPPER" ]]; then
    rm -f "$WRAPPER"
    echo "[removed] $WRAPPER"
else
    echo "[skip] $WRAPPER not found"
fi

# ── 2. Remove job directory ──────────────────────────────────────────────────
if [[ -d "$JOB_DIR" ]]; then
    rm -rf "$JOB_DIR"
    echo "[removed] $JOB_DIR"
else
    echo "[skip] $JOB_DIR not found"
fi

# ── 3. Remove user and home directory ────────────────────────────────────────
if id "$LANE_USER" &>/dev/null; then
    # Kill any processes running as fm-claude first
    pkill -u "$LANE_USER" 2>/dev/null || true
    # Remove user and home directory
    userdel --remove "$LANE_USER" 2>/dev/null || userdel "$LANE_USER" 2>/dev/null || true
    echo "[removed] user $LANE_USER"
else
    echo "[skip] user $LANE_USER not found"
fi

# Clean up home directory if userdel --remove didn't do it
if [[ -d "$LANE_HOME" ]]; then
    rm -rf "$LANE_HOME"
    echo "[removed] home directory $LANE_HOME"
fi

echo ""
echo "========================================"
echo " deprovision_claude_lane.sh DONE"
echo "========================================"
echo " To also revert WSL mount lockdown:"
echo "   1. Remove the [automount] block from /etc/wsl.conf"
echo "   2. Run: wsl --shutdown (from PowerShell)"
