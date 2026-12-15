#!/bin/sh
# From a fresh clone to a working OpenSkydive.app in one command.
#
#   scripts/install.sh            Python brain in .venv + OpenSkydive.app (release build)
#   scripts/install.sh --debug    faster debug build of the app
#   scripts/install.sh --brain    only the Python brain (no Swift build)
#   scripts/install.sh --open     open OpenSkydive.app when done
#
# Needs macOS 14+, the Command Line Tools (Swift 6) and Python 3.11+ (or uv,
# which fetches Python for you). Installs pinned dependencies only, into
# .venv inside this folder. Writes one small file that tells the app where
# its brain lives: ~/Library/Application Support/OpenSkydive/brain.json.
# Nothing is installed system-wide and no key is asked for here.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

APP_BUILD=1
OPEN=0
for arg in "$@"; do
  case "$arg" in
    --debug) OPENSKYDIVE_CONFIG=debug; export OPENSKYDIVE_CONFIG ;;
    --brain) APP_BUILD=0 ;;
    --open) OPEN=1 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg (see --help)"; exit 2 ;;
  esac
done

step() { printf '\n==> %s\n' "$1"; }
fail() { printf '\nerror: %s\n' "$1" >&2; exit 1; }
START=$(date +%s)

[ "$(uname -s)" = Darwin ] || fail "OpenSkydive runs on macOS only."
MACOS_MAJOR=$(sw_vers -productVersion | cut -d. -f1)
[ "$MACOS_MAJOR" -ge 14 ] || fail "OpenSkydive needs macOS 14 or newer (this Mac has $(sw_vers -productVersion))."

# ---------------------------------------------------------------- Python brain
step "Python brain (.venv)"
VENV="$ROOT/.venv"
UV="$(command -v uv || true)"
pick_python() {
  for name in python3.13 python3.12 python3.11 python3; do
    p="$(command -v "$name" || true)"
    [ -n "$p" ] || continue
    if "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      echo "$p"; return 0
    fi
  done
  return 1
}
if [ ! -x "$VENV/bin/python" ] || ! "$VENV/bin/python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
  rm -rf "$VENV"
  if [ -n "$UV" ]; then
    "$UV" venv --quiet --python ">=3.11" "$VENV"
  else
    PY="$(pick_python)" || fail "Python 3.11 or newer is missing. Install uv (https://docs.astral.sh/uv/) or Python from python.org or Homebrew (brew install python)."
    "$PY" -m venv "$VENV"
  fi
fi
echo "    $("$VENV/bin/python" --version) at $VENV"
if [ -n "$UV" ]; then
  "$UV" pip install --quiet --python "$VENV/bin/python" -e "$ROOT"
else
  "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check -e "$ROOT"
fi
"$VENV/bin/python" -m openskydive.cli --version >/dev/null || fail "the brain did not import; see the pip output above"
echo "    brain installed (pinned dependencies)"

# Tell the app where its brain is. Paths only, never keys.
SUPPORT="$HOME/Library/Application Support/OpenSkydive"
mkdir -p "$SUPPORT"
"$VENV/bin/python" -c 'import json, sys; json.dump({"python": sys.argv[1], "root": sys.argv[2]}, open(sys.argv[3], "w"), indent=2)' \
  "$VENV/bin/python" "$ROOT" "$SUPPORT/brain.json"
echo "    recorded in $SUPPORT/brain.json"

# ---------------------------------------------------------------- Swift app
if [ "$APP_BUILD" = 1 ]; then
  step "OpenSkydive.app (Swift)"
  command -v swift >/dev/null 2>&1 || fail "Swift is missing. Install the Command Line Tools: xcode-select --install"
  SWIFT_VERSION=$(swift --version 2>/dev/null | sed -n 's/.*Swift version \([0-9]*\)\..*/\1/p' | head -1)
  [ "${SWIFT_VERSION:-0}" -ge 6 ] || fail "Swift 6 or newer is needed (found: $(swift --version 2>&1 | head -1)). Update the Command Line Tools."
  "$ROOT/app/scripts/bundle.sh"
fi

# ---------------------------------------------------------------- done
END=$(date +%s)
step "Ready in $((END - START)) s"
if [ "$APP_BUILD" = 1 ]; then
  echo "    open app/build/OpenSkydive.app     the app starts its brain by itself"
fi
echo "    make doctor                     check permissions and keys, with fixes in plain words"
echo "    make brain                      run the brain by hand (for the CLI or another client)"
if [ "$OPEN" = 1 ] && [ "$APP_BUILD" = 1 ]; then
  open "$ROOT/app/build/OpenSkydive.app"
fi
