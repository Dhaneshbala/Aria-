#!/bin/bash
# Rebuild the thin, git-ignored Study Buddy.app from tracked packaging files.
#
# The bundle contains no Python or frontend build output: it is a Finder
# launcher for backend/aria_window.py, which starts the sidecar and window.
# Rebuild after changing packaging/desktop/* or to recover a deleted bundle.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/packaging/desktop"
APP="$ROOT/Study Buddy.app"

for file in Info.plist StudyBuddy StudyBuddy.icns; do
  if [[ ! -f "$SRC/$file" ]]; then
    echo "error: missing packaging file: $SRC/$file" >&2
    exit 1
  fi
done
if [[ ! -f "$ROOT/frontend/dist/index.html" ]]; then
  echo "error: frontend/dist/index.html is missing; run:" >&2
  echo "  cd '$ROOT/frontend' && npm run build" >&2
  exit 1
fi

STAGE="$(mktemp -d "${TMPDIR:-/tmp}/aria-desktop-build.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/Study Buddy.app/Contents/MacOS" \
  "$STAGE/Study Buddy.app/Contents/Resources"
install -m 644 "$SRC/Info.plist" "$STAGE/Study Buddy.app/Contents/Info.plist"
install -m 755 "$SRC/StudyBuddy" "$STAGE/Study Buddy.app/Contents/MacOS/StudyBuddy"
install -m 644 "$SRC/StudyBuddy.icns" \
  "$STAGE/Study Buddy.app/Contents/Resources/StudyBuddy.icns"

# Replace only after the complete bundle exists. It is generated and ignored.
rm -rf "$APP"
mv "$STAGE/Study Buddy.app" "$APP"
xattr -cr "$APP" 2>/dev/null || true

echo "Built $APP"
echo "Next: scripts/desktop_sign.sh  (ad-hoc local signing)"
