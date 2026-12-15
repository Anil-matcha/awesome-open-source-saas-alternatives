#!/bin/sh
# Build dist/OpenSkydive.dmg: OpenSkydive.app with its brain inside, for a Mac with
# no Command Line Tools, no Python and no clone (macOS 14+, Apple silicon).
#
#   scripts/build_dmg.sh             build, sign, and notarize when credentials are set
#   scripts/build_dmg.sh --check     then run scripts/check_dmg.sh on the result
#
# The build machine needs what `make app` needs (Command Line Tools with
# Swift 6, Python 3.11+ to run the helper) plus network for the pinned runtime
# and the pinned wheels. Signing and notarization are driven by environment
# variables (names only below, values never printed):
#
#   OPENSKYDIVE_SIGN_ID          "Developer ID Application: Name (TEAMID)", in the login keychain
#   OPENSKYDIVE_NOTARY_PROFILE   notarytool keychain profile (xcrun notarytool store-credentials NAME)
#     or OPENSKYDIVE_NOTARY_KEY + OPENSKYDIVE_NOTARY_KEY_ID + OPENSKYDIVE_NOTARY_ISSUER (App Store Connect API key)
#
# Without OPENSKYDIVE_SIGN_ID the app and DMG are ad-hoc signed and notarization is
# skipped (said clearly at the end). With OPENSKYDIVE_SIGN_ID and only part of the
# notary key set, the build stops. Output: dist/OpenSkydive.dmg, dist/SHA256SUMS.
# Intermediate files: build/dmg/ (OPENSKYDIVE_DMG_WORK to move it).
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="${OPENSKYDIVE_DMG_WORK:-$ROOT/build/dmg}"
DIST="${OPENSKYDIVE_DMG_DIST:-$ROOT/dist}"
DMG="$DIST/OpenSkydive.dmg"
CHECK=0
for arg in "$@"; do
  case "$arg" in
    --check) CHECK=1 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg (see --help)"; exit 2 ;;
  esac
done

step() { printf '\n==> %s\n' "$1"; }
fail() { printf '\nerror: %s\n' "$1" >&2; exit 1; }
START=$(date +%s)

[ "$(uname -s)" = Darwin ] || fail "the DMG is built on macOS"
[ "$(uname -m)" = arm64 ] || fail "the bundled runtime is Apple silicon only for now; build on an Apple silicon Mac"
command -v swift >/dev/null 2>&1 || fail "Swift is missing on this build machine: xcode-select --install"

pick_python() {
  for p in "$ROOT/.venv/bin/python" "$(command -v python3.13 || true)" "$(command -v python3.12 || true)" \
           "$(command -v python3.11 || true)" "$(command -v python3 || true)"; do
    [ -n "$p" ] && [ -x "$p" ] || continue
    if "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      echo "$p"; return 0
    fi
  done
  return 1
}
HOST_PY="$(pick_python)" || fail "the build helper needs Python 3.11+ on the build machine (make brain-only, or brew install python)"
HELPER="$ROOT/scripts/dmg_brain.py"

MODE="$("$HOST_PY" "$HELPER" plan --field mode)"
IDENTITY="$("$HOST_PY" "$HELPER" plan --field identity)"
WHY="$("$HOST_PY" "$HELPER" plan --field why)"
step "Release plan: $MODE ($WHY)"
[ "$MODE" != error ] || fail "$WHY"

# ---------------------------------------------------------------- app
step "OpenSkydive.app (release build)"
OPENSKYDIVE_CONFIG=release "$ROOT/app/scripts/bundle.sh"
mkdir -p "$WORK" "$DIST"
STAGE="$WORK/stage"
rm -rf "$STAGE"
mkdir -p "$STAGE"
ditto "$ROOT/app/build/OpenSkydive.app" "$STAGE/OpenSkydive.app"
APP="$STAGE/OpenSkydive.app"
# Debug symbols carry this machine's build paths (object files, home folder):
# strip them before signing. check_dmg.sh greps the result for the build root.
strip -S "$APP/Contents/MacOS/OpenSkydive"

# ---------------------------------------------------------------- brain
step "Bundled brain (pinned runtime and dependencies)"
"$HOST_PY" "$HELPER" stage --app "$APP" --cache "$WORK/cache"

step "Signature"
"$HOST_PY" "$HELPER" sign --app "$APP" --identity "$IDENTITY" --work "$WORK"

# Every build, not only with --check: a DMG never ships with this machine's paths.
step "Leak check"
"$HOST_PY" "$HELPER" leaks --app "$APP"

notarize() {  # file
  NOTARY_ARGS="$("$HOST_PY" "$HELPER" plan --field notary)"
  # One argument per line (a key path may contain spaces).
  OLDIFS="$IFS"; IFS='
'
  # shellcheck disable=SC2086
  xcrun notarytool submit "$1" $NOTARY_ARGS --wait --timeout 30m
  IFS="$OLDIFS"
}

if [ "$MODE" = notarize ]; then
  step "Notarize and staple the app"
  ZIP="$WORK/OpenSkydive-notarize.zip"
  rm -f "$ZIP"
  ditto -c -k --keepParent "$APP" "$ZIP"
  notarize "$ZIP"
  xcrun stapler staple "$APP"
  rm -f "$ZIP"
fi

# ---------------------------------------------------------------- dmg
step "OpenSkydive.dmg"
ROOTDIR="$WORK/dmgroot"
rm -rf "$ROOTDIR" "$DMG"
mkdir -p "$ROOTDIR"
ditto "$APP" "$ROOTDIR/OpenSkydive.app"
ln -s /Applications "$ROOTDIR/Applications"
hdiutil create -quiet -volname OpenSkydive -srcfolder "$ROOTDIR" -fs APFS -format ULMO -ov "$DMG"
rm -rf "$ROOTDIR"
if [ -n "$IDENTITY" ]; then
  codesign --force --timestamp --sign "$IDENTITY" "$DMG"
fi
if [ "$MODE" = notarize ]; then
  step "Notarize and staple the DMG"
  notarize "$DMG"
  xcrun stapler staple "$DMG"
  xcrun stapler validate "$DMG"
  spctl --assess --type open --context context:primary-signature --verbose "$DMG"
fi
hdiutil verify -quiet "$DMG"
( cd "$DIST" && shasum -a 256 OpenSkydive.dmg > SHA256SUMS )

# ---------------------------------------------------------------- done
END=$(date +%s)
SIZE=$(du -h "$DMG" | cut -f1 | tr -d ' ')
step "Built $DMG ($SIZE) in $((END - START)) s"
cat "$DIST/SHA256SUMS"
case "$MODE" in
  notarize) echo "    Developer ID signed, notarized and stapled (app and DMG)." ;;
  signed)
    echo "    Developer ID signed. NOTARIZATION SKIPPED: $WHY."
    echo "    Gatekeeper will block it on other Macs until it is notarized." ;;
  *)
    echo "    Ad-hoc signed. NOTARIZATION SKIPPED: $WHY."
    echo "    Fine on this Mac; on another Mac, Gatekeeper blocks a downloaded copy"
    echo "    (right-click > Open, or System Settings > Privacy & Security > Open Anyway)." ;;
esac
echo "    Check it: scripts/check_dmg.sh $DMG"
if [ "$CHECK" = 1 ]; then
  "$ROOT/scripts/check_dmg.sh" "$DMG"
fi
