#!/usr/bin/env bash
# vendor/ircserv/build.sh
#
# Reproducibly builds ft_irc ircserv from the read-only source at
# /mnt/d/Projects/42/ft_irc and copies the resulting binary here.
# Run from WSL (Ubuntu 24.04).  Never run inside the source tree.
#
# Usage:
#   wsl -e bash -lc "bash /mnt/d/claude_workspace/ai-agent-cli/vendor/ircserv/build.sh"
#
# Why a separate build dir:
#   The source tree at /mnt/d/Projects/42/ft_irc is treated as read-only
#   reference material (42 School project).  Compilation artefacts (obj/,
#   binary) must not be written there to avoid polluting it.

set -euo pipefail

SOURCE_DIR="/mnt/d/Projects/42/ft_irc"
BUILD_DIR="${HOME}/cheng_ircserv_build"
DEST_DIR="/mnt/d/claude_workspace/ai-agent-cli/vendor/ircserv"
BINARY="ircserv"

echo "[build.sh] Copying source to ${BUILD_DIR} ..."
rm -rf "${BUILD_DIR}"
cp -r "${SOURCE_DIR}" "${BUILD_DIR}"

echo "[build.sh] Building (make fclean && make) ..."
cd "${BUILD_DIR}"
make fclean
make

echo "[build.sh] Copying binary to ${DEST_DIR}/${BINARY} ..."
cp "${BUILD_DIR}/${BINARY}" "${DEST_DIR}/${BINARY}"

echo "[build.sh] Computing SHA-256 ..."
SHA=$(sha256sum "${DEST_DIR}/${BINARY}" | awk '{print $1}')
echo "${SHA}  ${BINARY}" > "${DEST_DIR}/ircserv.sha256"
echo "[build.sh] Checksum: ${SHA}"
echo "[build.sh] Done."
