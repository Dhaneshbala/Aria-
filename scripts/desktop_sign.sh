#!/bin/bash
# Sign (and optionally notarize) the thin Study Buddy.app desktop launcher.
#
# Ad-hoc signing needs no Apple account and is useful for local development:
#   scripts/desktop_sign.sh
#
# Developer ID signing + notarization needs an Apple Developer certificate and
# a stored notarytool profile (external blockers; never put secrets here):
#   scripts/desktop_sign.sh \
#     --identity "Developer ID Application: Name (TEAMID)" \
#     --notarize --profile aria-notary
#
# The bundle is git-ignored. Re-running is safe.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$ROOT/Study Buddy.app"
IDENTITY="-"
NOTARIZE=0
PROFILE="${ARIA_NOTARY_PROFILE:-}"

usage() {
  sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --identity)
      [[ $# -ge 2 ]] || { echo "error: --identity needs a value" >&2; exit 2; }
      IDENTITY="$2"
      shift 2
      ;;
    --notarize)
      NOTARIZE=1
      shift
      ;;
    --profile)
      [[ $# -ge 2 ]] || { echo "error: --profile needs a value" >&2; exit 2; }
      PROFILE="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "error: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ ! -d "$APP" ]]; then
  echo "error: missing app bundle: $APP" >&2
  echo "Assemble Study Buddy.app from the repository launcher first." >&2
  exit 1
fi
if [[ ! -f "$ROOT/frontend/dist/index.html" ]]; then
  echo "error: frontend/dist/index.html is missing; run:" >&2
  echo "  cd '$ROOT/frontend' && npm run build" >&2
  exit 1
fi
if ! command -v codesign >/dev/null 2>&1; then
  echo "error: codesign is unavailable (install Xcode Command Line Tools)" >&2
  exit 1
fi

# Finder metadata / quarantine xattrs make codesign refuse the bundle with
# "resource fork, Finder information, or similar detritus not allowed".
# The bundle is a generated, git-ignored thin launcher, so clearing these is
# safe and repeatable.
xattr -cr "$APP" 2>/dev/null || true
find "$APP" -name '.DS_Store' -delete

if [[ "$IDENTITY" == "-" ]]; then
  echo "Signing ad-hoc (local use only; not notarizable, not distributable)."
  codesign --force --deep --sign - "$APP"
else
  echo "Signing with Developer ID and hardened runtime."
  codesign --force --deep --options runtime --timestamp --sign "$IDENTITY" "$APP"
fi

codesign --verify --deep --strict --verbose=2 "$APP"
echo "Signature verified: $APP"
codesign -dv --verbose=2 "$APP" 2>&1 | grep -E 'Identifier=|Authority=|TeamIdentifier=|Signature=' || true

if [[ "$NOTARIZE" -eq 1 ]]; then
  if [[ "$IDENTITY" == "-" ]]; then
    echo "error: --notarize requires --identity (an Apple Developer ID)" >&2
    exit 2
  fi
  if [[ -z "$PROFILE" ]]; then
    echo "error: set ARIA_NOTARY_PROFILE or pass --profile (xcrun notarytool store-credentials)" >&2
    exit 2
  fi
  if ! command -v xcrun >/dev/null 2>&1; then
    echo "error: xcrun is unavailable" >&2
    exit 2
  fi
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  ZIP="$TMP/StudyBuddy.zip"
  echo "Creating notarization archive (temporary, not committed)."
  ditto -c -k --keepParent "$APP" "$ZIP"
  echo "Submitting to Apple notary service; this can take several minutes."
  xcrun notarytool submit "$ZIP" --keychain-profile "$PROFILE" --wait
  xcrun stapler staple "$APP"
  xcrun stapler validate "$APP"
  spctl --assess --type execute --verbose=2 "$APP" || {
    echo "warning: spctl assessment still failed; check the certificate/notary log" >&2
    exit 1
  }
  echo "Notarized, stapled and Gatekeeper-assessed."
fi

echo
echo "Next: ARIA_WINDOW_REPORT=1 .venv/bin/python backend/aria_window.py"
