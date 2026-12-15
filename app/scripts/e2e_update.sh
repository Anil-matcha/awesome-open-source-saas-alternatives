#!/bin/sh
# Built-in updates end to end, all on this Mac (design: src/openskydive/update.py):
#   two ad-hoc signed stub apps (0.2.0 and 0.3.0) in .scratch/e2e-update,
#   0.3.0 in a DMG published on a fake GitHub on 127.0.0.1 with a signed
#   manifest (a throwaway key made for this run), then `openskydive-client update` (the
#   app's own updater code) refuses every tampered release, upgrades the
#   0.2.0 stub after two confirmations, and rolls it back after its brain
#   fails twice.
# Never touches /Applications, the real app's settings, ~/.openskydive or brain.json.
#   app/scripts/e2e_update.sh            (needs .venv: make venv)
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PY="${PYTHON:-$ROOT/.venv/bin/python}"
OPENSKYDIVE_CLIENT="$ROOT/app/.build/debug/openskydive-client"
FAKE="$ROOT/tests/fake_github.py"
W="$ROOT/.scratch/e2e-update"
APPS="$W/Applications"
APP="$APPS/OpenSkydive.app"
PROFILE="$W/profile"
ID="ai.openskydive.app.e2e-stub"

[ -x "$PY" ] || { echo "missing $PY: run make venv" >&2; exit 2; }
if [ ! -x "$OPENSKYDIVE_CLIENT" ]; then swift build --package-path "$ROOT/app" --product openskydive-client >/dev/null; fi

rm -rf "$W"
mkdir -p "$APPS" "$PROFILE" "$W/v3" "$W/feed"
# Every disk image attached from this run's folder, by whole-disk device.
our_images() {
  /usr/bin/hdiutil info | awk -v w="$W/" '/^image-path/ { p = index($0, w) > 0; next } p && /^\/dev\/disk[0-9]+[ \t]/ { print $1; p = 0 }'
}
cleanup() {
  [ -n "${SERVER:-}" ] && kill "$SERVER" 2>/dev/null || true
  for d in $(our_images); do /usr/bin/hdiutil detach "$d" -force -quiet 2>/dev/null || true; done
}
trap cleanup EXIT
trap 'exit 130' INT TERM

T0=$(date +%s)
pass=0
ok() { pass=$((pass + 1)); echo "ok   $*"; }
die() { echo "FAIL $*" >&2; exit 1; }
version() { /usr/bin/plutil -extract CFBundleShortVersionString raw "$1/Contents/Info.plist"; }

make_app() {  # make_app DIR VERSION
  mkdir -p "$1/Contents/MacOS" "$1/Contents/Resources"
  printf '#!/bin/sh\necho "stub %s"\n' "$2" > "$1/Contents/MacOS/OpenSkydive"
  chmod 755 "$1/Contents/MacOS/OpenSkydive"
  /usr/bin/plutil -create xml1 "$1/Contents/Info.plist"
  /usr/bin/plutil -insert CFBundleIdentifier -string "$ID" "$1/Contents/Info.plist"
  /usr/bin/plutil -insert CFBundleShortVersionString -string "$2" "$1/Contents/Info.plist"
  /usr/bin/plutil -insert CFBundleExecutable -string OpenSkydive "$1/Contents/Info.plist"
  /usr/bin/plutil -insert CFBundlePackageType -string APPL "$1/Contents/Info.plist"
  /usr/bin/codesign --force --sign - "$1" 2>/dev/null
}

# ------------------------------------------------------------------ fixtures
make_app "$APP" 0.2.0
make_app "$W/v3/OpenSkydive.app" 0.3.0
/usr/bin/hdiutil create -quiet -volname OpenSkydive -srcfolder "$W/v3" -format UDZO -ov "$W/OpenSkydive-macOS.dmg"
"$PY" -I "$FAKE" keygen --private "$W/key.b64" --public "$W/keys.json"
"$PY" -I "$FAKE" release --dir "$W/feed" --version 0.3.0 --asset "macos-arm64=$W/OpenSkydive-macOS.dmg" --key "$W/key.b64" >/dev/null
REL="$W/feed/v0.3.0"
"$PY" -I "$FAKE" serve --dir "$W/feed" --port-file "$W/port" >"$W/server.log" 2>&1 &
SERVER=$!
i=0
while [ ! -s "$W/port" ]; do i=$((i + 1)); [ $i -lt 100 ] || die "fake GitHub did not start"; sleep 0.1; done
OPENSKYDIVE_UPDATE_TEST_FEED="http://127.0.0.1:$(cat "$W/port")"
OPENSKYDIVE_UPDATE_TEST_KEYS="$W/keys.json"
export OPENSKYDIVE_UPDATE_TEST_FEED OPENSKYDIVE_UPDATE_TEST_KEYS
echo "fixtures ready in $(( $(date +%s) - T0 ))s, fake GitHub at $OPENSKYDIVE_UPDATE_TEST_FEED"

upd() { "$OPENSKYDIVE_CLIENT" update "$@" --app "$APP" --profile "$PROFILE" --python "$PY" 2>>"$W/openskydive-client.err"; }
unchanged() {  # the installed stub is still 0.2.0, nothing staged next to it
  [ "$(version "$APP")" = 0.2.0 ] || die "$1: the installed app changed"
  [ "$(ls -A "$APPS")" = OpenSkydive.app ] || die "$1: something was left next to the app: $(ls -A "$APPS")"
}
refused() {  # refused NAME WORDS: install must fail with WORDS and change nothing
  if out=$(upd install --confirm download,restart); then die "$1 was installed: $out"; fi
  echo "$out" | grep -q "$2" || die "$1: expected '$2', got: $out"
  unchanged "$1"
  ok "$1 refused: $(echo "$out" | tail -1 | sed 's/.*"error":"\([^"]*\)".*/\1/')"
}

# ------------------------------------------------------------- tamper cases
cp "$REL/openskydive-update.json.sig" "$W/good.sig"
"$PY" -I -c 'import base64,sys; sys.stdout.write(base64.b64encode(bytes(64)).decode())' > "$REL/openskydive-update.json.sig"
refused "bad signature" "not signed by OpenSkydive"
cp "$W/good.sig" "$REL/openskydive-update.json.sig"

cp "$REL/OpenSkydive-macOS.dmg" "$W/good.dmg"
printf 'X' | dd of="$REL/OpenSkydive-macOS.dmg" bs=1 seek=2000 conv=notrunc 2>/dev/null
refused "bad hash" "SHA-256"
cp "$W/good.dmg" "$REL/OpenSkydive-macOS.dmg"

/usr/bin/plutil -replace CFBundleShortVersionString -string 0.4.0 "$APP/Contents/Info.plist"
if out=$(upd install --confirm download,restart); then die "downgrade installed: $out"; fi
echo "$out" | grep -q '"up_to_date"' || die "downgrade: expected up_to_date, got: $out"
/usr/bin/plutil -replace CFBundleShortVersionString -string 0.2.0 "$APP/Contents/Info.plist"
/usr/bin/codesign --force --sign - "$APP" 2>/dev/null
ok "downgrade refused: a 0.4.0 install is not offered 0.3.0"

# ---------------------------------------------------------------- upgrade
out=$(upd check) || die "check failed: $out"
echo "$out" | grep -q '"version":"0.3.0"' || die "check: $out"
ok "check offers 0.3.0 to 0.2.0"

if out=$(upd install --confirm download); then die "installed without the restart confirmation"; fi
[ "$(version "$APP")" = 0.2.0 ] || die "installed without the restart confirmation"
[ "$(version "$APPS/.OpenSkydive-update.app")" = 0.3.0 ] || die "nothing staged after Download"
ok "after Download alone, 0.3.0 is only staged (hidden, verified); the app is unchanged"

T1=$(date +%s)
out=$(upd install --confirm download,restart) || die "install failed: $out"
echo "$out" | sed 's/^/     /'
[ "$(version "$APP")" = 0.3.0 ] || die "installed app is $(version "$APP")"
[ "$(version "$PROFILE/OpenSkydive-previous.app")" = 0.2.0 ] || die "previous app not kept"
[ "$(ls -A "$APPS")" = OpenSkydive.app ] || die "left over next to the app: $(ls -A "$APPS")"
/usr/bin/codesign --verify --strict "$APP" || die "installed app signature broken"
[ "$("$APP/Contents/MacOS/OpenSkydive")" = "stub 0.3.0" ] || die "installed app does not run"
ok "upgraded 0.2.0 -> 0.3.0 in $(( $(date +%s) - T1 ))s, old one kept in the profile"

# ---------------------------------------------------------------- rollback
out=$(upd brain --result fail); echo "$out" | grep -q '"health":"watching"' || die "first failure: $out"
out=$(upd brain --result fail); echo "$out" | grep -q '"to":"0.2.0"' || die "second failure: $out"
ok "brain failed twice: offers to go back to 0.2.0"
out=$(upd rollback --confirm yes) || die "rollback failed: $out"
unchanged "rollback"
[ ! -e "$PROFILE/update-state.json" ] || die "state not cleared"
ok "rolled back to 0.2.0"

[ -z "$(our_images)" ] || die "disk images left attached: $(our_images)"
ok "no disk image left attached"
echo "PASS $pass checks in $(( $(date +%s) - T0 ))s"
rm -rf "$W"
