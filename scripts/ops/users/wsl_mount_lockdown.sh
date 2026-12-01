#!/usr/bin/env bash
# wsl_mount_lockdown.sh — restrict Windows drive automount permissions in WSL
# Run as root inside WSL Ubuntu: sudo bash wsl_mount_lockdown.sh
# WHY: default WSL automount gives all Linux users full access to /mnt/c etc.
#      Setting umask=077 means newly mounted files are only accessible to the
#      Windows user that owns the drive, not to fm-claude or other lane users.
#
# After running this script, you MUST run: wsl --shutdown
# (from PowerShell/cmd on Windows) to apply the new config.
#
# Undo: remove the [automount] block from /etc/wsl.conf and run wsl --shutdown
set -euo pipefail

WSL_CONF="/etc/wsl.conf"
BACKUP="${WSL_CONF}.bak.$(date +%Y%m%d%H%M%S)"

# ── Idempotency check ─────────────────────────────────────────────────────────
if grep -q 'umask=077' "$WSL_CONF" 2>/dev/null; then
    echo "[ok] wsl.conf already has umask=077 — no change needed"
    echo "     If you recently changed it, make sure to run: wsl --shutdown"
    exit 0
fi

# ── Back up existing config ───────────────────────────────────────────────────
if [[ -f "$WSL_CONF" ]]; then
    cp "$WSL_CONF" "$BACKUP"
    echo "[backup] $WSL_CONF -> $BACKUP"
fi

# ── Remove any existing [automount] block to avoid duplication ───────────────
if [[ -f "$WSL_CONF" ]]; then
    # Remove lines from [automount] to the next section header or end of file
    python3 - "$WSL_CONF" <<'EOF'
import sys, re
text = open(sys.argv[1]).read()
# Remove [automount] block (up to next [section] or end)
text = re.sub(r'\[automount\][^\[]*', '', text, flags=re.DOTALL)
open(sys.argv[1], 'w').write(text.rstrip() + '\n')
EOF
    echo "[ok] removed old [automount] block from $WSL_CONF"
fi

# ── Append new [automount] block ─────────────────────────────────────────────
cat >> "$WSL_CONF" <<'WSLCONF'

[automount]
options = "metadata,umask=077,fmask=077"
WSLCONF

echo "[ok] appended [automount] with umask=077,fmask=077 to $WSL_CONF"
echo ""
echo "========================================"
echo " IMPORTANT — wsl --shutdown required"
echo "========================================"
echo " The new mount options take effect only after a full WSL restart."
echo " From PowerShell or cmd.exe on Windows, run:"
echo ""
echo "     wsl --shutdown"
echo ""
echo " Then re-open your WSL terminal.  After restart, /mnt/d should NOT"
echo " be readable by fm-claude (verify with fm-verify.sh)."
