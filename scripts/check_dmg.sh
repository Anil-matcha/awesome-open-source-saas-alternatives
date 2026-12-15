#!/bin/sh
# Prove a OpenSkydive.dmg works on this Mac without any outside Python:
# mount it read-only, run the app's own self-test from the mounted volume with
# a PATH that has no Homebrew, pyenv, uv or system Python, and check that the
# app started its bundled brain, picked the Demo model and finished a dry run.
#
#   scripts/check_dmg.sh [path/to/OpenSkydive.dmg]      default: dist/OpenSkydive.dmg
#
# Uses only tools every Mac has (hdiutil, codesign, plutil, grep). Writes the
# self-test output (result.json, brain.log, three onboarding PNGs) to
# build/dmg/check/ (OPENSKYDIVE_CHECK_OUT to move it). Nothing is clicked or
# typed, no permission is asked, no key is read, the user's settings and
# history are untouched (see app/Sources/OpenSkydiveApp/SelfTest.swift).
set -eu
# Resolved (pwd -P), as dmg_brain.py resolves the paths it builds from, so a
# checkout reached through a symlink is still found by the leak check below.
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
DMG="${1:-$ROOT/dist/OpenSkydive.dmg}"
OUT="${OPENSKYDIVE_CHECK_OUT:-$ROOT/build/dmg/check}"
MNT="$ROOT/build/dmg/mnt"
CLEAN_PATH=/bin:/sbin

fail() { printf 'FAIL: %s\n' "$1" >&2; exit 1; }
[ -f "$DMG" ] || fail "no DMG at $DMG (run scripts/build_dmg.sh)"
rm -rf "$OUT"
mkdir -p "$OUT" "$MNT"

echo "== mount $DMG (read-only)"
hdiutil attach -quiet -nobrowse -readonly -noautoopen -mountpoint "$MNT" "$DMG"
trap 'hdiutil detach -quiet "$MNT" 2>/dev/null || hdiutil detach -quiet -force "$MNT" 2>/dev/null || true' EXIT INT TERM
APP="$MNT/OpenSkydive.app"
PY="$APP/Contents/Resources/brain/python/bin/python3"
[ -x "$PY" ] || fail "no bundled brain at $PY"
codesign --verify --strict --deep "$APP" || fail "the app's signature does not verify"
echo "   signature ok: $(codesign -dv "$APP" 2>&1 | grep -E '^(Authority|Signature)=' | head -1)"
echo "   runtime flags: $(codesign -dv "$APP" 2>&1 | grep -o 'flags=[^ ]*' | head -1)"
if spctl --assess --type execute "$APP" 2>/dev/null; then
  echo "   Gatekeeper: accepted"
else
  echo "   Gatekeeper: not accepted (expected for an ad-hoc or un-notarized build)"
fi

echo "== no build paths inside the app (the build root and the home folder)"
[ -n "${HOME:-}" ] || fail "HOME is not set"
HOME_P="$(cd "$HOME" && pwd -P)"
LEAKS="$(grep -r -l -a -F -e "$ROOT" -e "$HOME" -e "$HOME_P" "$APP" 2>/dev/null | head -5 || true)"
[ -z "$LEAKS" ] || fail "build paths inside the app (strip or rebuild): $LEAKS"
echo "   none"

echo "== no outside Python on the self-test PATH ($CLEAN_PATH)"
if env -i PATH="$CLEAN_PATH" /bin/sh -c 'command -v python3 || command -v python || command -v uv' >/dev/null; then
  fail "a Python or uv is reachable on $CLEAN_PATH"
fi
echo "   none"

echo "== OpenSkydive --self-test (onboarding > Demo model > disclosure > dry run)"
START=$(date +%s)
env -i HOME="$HOME" USER="${USER:-}" LOGNAME="${LOGNAME:-}" PATH="$CLEAN_PATH" \
  "$APP/Contents/MacOS/OpenSkydive" --self-test "$OUT" >"$OUT/self-test.out" 2>"$OUT/self-test.err" || true
END=$(date +%s)
[ -f "$OUT/result.json" ] || { cat "$OUT/self-test.err" >&2; fail "the self-test wrote no result"; }

field() { plutil -extract "$1" raw -o - "$OUT/result.json" 2>/dev/null || echo ""; }
OK="$(field ok)"
GATE="$(field disclosure_gate_held)"
DEMO="$(field demo)"
PROVIDER="$(field provider_spec)"
EXE="$(field brain_executable)"
BUNDLED="$(field brain_bundled)"
LINE="$(grep -m1 '^brain python:' "$OUT/brain.log" || true)"
echo "   provider:  $PROVIDER"
echo "   disclosure: dry run asked before accepting it held at the gate (no brain, no session, no frame): $GATE"
echo "   brain:     $EXE (bundled=$BUNDLED)"
echo "   brain log: $LINE"
echo "   dry run:   $DEMO, $(field planned_steps) steps planned in $(field seconds) s (self-test total $((END - START)) s)"
echo "   said:      $(field said)"

# The brain reports sys.executable as it was launched, which can differ from
# PY by a symlinked folder on the way (/var and /private/var, a symlinked
# checkout). Compare folders resolved on both sides; the file name is kept.
resolve() {
  d="$(dirname -- "$1")"
  if [ -d "$d" ]; then printf '%s/%s\n' "$(cd "$d" && pwd -P)" "$(basename -- "$1")"; else printf '%s\n' "$1"; fi
}
PY_R="$(resolve "$PY")"
LOGGED="${LINE#brain python: }"
LOGGED="${LOGGED%% (Python *}"

[ "$PROVIDER" = "fake:demo" ] || fail "onboarding did not reach the Demo model"
[ "$GATE" = "true" ] || fail "something connected before the disclosure was accepted"
[ "$BUNDLED" = "true" ] && [ "$(resolve "$EXE")" = "$PY_R" ] || fail "the app did not start its bundled brain"
case "$LINE" in
  "brain python: "*" (Python "*", bundled in OpenSkydive.app)") ;;
  *) fail "the brain's startup log does not name the bundled interpreter" ;;
esac
[ "$(resolve "$LOGGED")" = "$PY_R" ] || fail "the brain's startup log names another interpreter: $LOGGED"
[ "$OK" = "true" ] && [ "$DEMO" = "done" ] || fail "the dry run did not finish: $DEMO"
echo "PASS ($OUT)"
