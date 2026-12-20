#!/usr/bin/env bash
# Extract the Strata AppImage payload (host + node + control + harness) for the
# fnOS fpk build. Run on Linux (or via WSL from Windows).
#
# Usage: extract_appimage.sh <AppImage> <output-dir>
set -euo pipefail

if [ $# -ne 2 ]; then
  echo "usage: $0 <AppImage> <output-dir>" >&2
  exit 2
fi
APPIMAGE="$1"
OUT="$2"

[ -f "$APPIMAGE" ] || { echo "ERROR: AppImage not found: $APPIMAGE" >&2; exit 1; }
chmod +x "$APPIMAGE" 2> /dev/null || true

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

ROOT=""
# Preferred: the AppImage runtime's own extractor (works without FUSE).
if (cd "$TMP" && "$APPIMAGE" --appimage-extract > /dev/null 2>&1) && [ -d "$TMP/squashfs-root" ]; then
  ROOT="$TMP/squashfs-root"
  echo "extracted via --appimage-extract" >&2
# Fallback: squashfs-tools.
elif command -v unsquashfs > /dev/null 2>&1; then
  echo "extracting via unsquashfs" >&2
  unsquashfs -f -d "$TMP/squashfs-root" "$APPIMAGE" > /dev/null
  ROOT="$TMP/squashfs-root"
else
  echo "ERROR: neither --appimage-extract nor unsquashfs is available." >&2
  echo "       install squashfs-tools (Debian/Ubuntu: apt-get install squashfs-tools)" >&2
  exit 1
fi

# Locate the install layout: the directory containing host/server/index.mjs.
HOST_ENTRY="$(find "$ROOT" -type f -path '*/host/server/index.mjs' 2> /dev/null | head -n 1)"
[ -n "$HOST_ENTRY" ] || { echo "ERROR: host/server/index.mjs not found in the AppImage" >&2; exit 1; }
INSTALL_DIR="$(cd "$(dirname "$HOST_ENTRY")/../.." && pwd)"
echo "install layout: $INSTALL_DIR" >&2

mkdir -p "$OUT"
for part in host node control harness engine-bundle; do
  if [ -d "$INSTALL_DIR/$part" ]; then
    rm -rf "$OUT/$part"
    cp -a "$INSTALL_DIR/$part" "$OUT/$part"
    echo "payload part: $part" >&2
  else
    echo "payload part: $part (not present, skipped)" >&2
  fi
done

# Assert the essentials the fpk needs.
[ -f "$OUT/host/server/index.mjs" ] || { echo "ERROR: payload missing host/server/index.mjs" >&2; exit 1; }
[ -f "$OUT/host/dist/index.html" ] || { echo "ERROR: payload missing host/dist/index.html" >&2; exit 1; }
NODE_BIN=""
for c in "$OUT/node/node" "$OUT/node/bin/node"; do
  [ -x "$c" ] && NODE_BIN="$c" && break
done
[ -n "$NODE_BIN" ] || { echo "ERROR: payload missing the bundled node runtime" >&2; exit 1; }
[ -d "$OUT/control" ] || { echo "ERROR: payload missing control/" >&2; exit 1; }

# Versions (best effort; used for provenance).
STRATA_VER="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$OUT/host/package.json" 2> /dev/null | head -n 1)"
NODE_VER="$("$NODE_BIN" --version 2> /dev/null | tr -d 'v' || echo unknown)"
CTRL_VER="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$OUT/control/BUNDLE.json" 2> /dev/null | head -n 1)"

cat > "$OUT/payload-info.json" <<EOF
{
  "strata_version": "${STRATA_VER:-unknown}",
  "node_version": "${NODE_VER:-unknown}",
  "control_version": "${CTRL_VER:-unknown}"
}
EOF
echo "payload OK -> $OUT" >&2
