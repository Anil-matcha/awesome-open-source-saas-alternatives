#!/usr/bin/env bash
# Build OpenSkydive-x86_64.AppImage: the Linux client plus the brain on a
# standalone CPython, in one file. Builds only; never uploads or publishes.
#
#   clients/linux/packaging/build-appimage.sh [--no-pipewire]
#
# Linux x86_64 only. Needs: cargo (pinned toolchain), libpipewire-0.3-dev and
# clang (unless --no-pipewire), curl, sha256sum, tar, file. Every download is
# pinned and checked against its SHA-256 before use; the brain's Python
# dependencies are the exact pins in pyproject.toml, wheels only.
#
# Output: .scratch/appimage/OpenSkydive-x86_64.AppImage
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
OUT="$ROOT/.scratch/appimage"
CACHE="$OUT/cache"
APPDIR="$OUT/OpenSkydive.AppDir"
FEATURES="--features pipewire"
[ "${1:-}" = "--no-pipewire" ] && FEATURES=""

if [ "$(uname -s)-$(uname -m)" != "Linux-x86_64" ]; then
  echo "build-appimage.sh runs on Linux x86_64 only" >&2
  exit 2
fi

# name|url|sha256
PYTHON="cpython-3.12.16+20261124-x86_64-unknown-linux-gnu-install_only.tar.gz|https://github.com/astral-sh/python-build-standalone/releases/download/20261124/cpython-3.12.16%2B20261124-x86_64-unknown-linux-gnu-install_only.tar.gz|6774c7f49ee21c1723f7ac91961a5bf9f3ee3ae6e4d82ff58bd358958b546461"
TOOL="appimagetool-1.9.1-x86_64.AppImage|https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage|ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"
RUNTIME="runtime-20251108-x86_64|https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64|2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d"

fetch() { # spec -> prints the verified local path
  local name url sum
  IFS='|' read -r name url sum <<<"$1"
  mkdir -p "$CACHE"
  if [ ! -f "$CACHE/$name" ]; then
    curl --fail --location --proto '=https' --silent --show-error -o "$CACHE/$name.part" "$url"
    mv "$CACHE/$name.part" "$CACHE/$name"
  fi
  if ! echo "$sum  $CACHE/$name" | sha256sum --check --status; then
    echo "checksum mismatch for $name; deleting it" >&2
    rm -f "$CACHE/$name"
    exit 1
  fi
  echo "$CACHE/$name"
}

echo "1/6 client (release$( [ -n "$FEATURES" ] && echo ', pipewire'))"
# No build machine paths in the binary (panic locations, debug strings):
# the repo, the cargo home and the home directory are remapped. Whichever
# mapping wins for a path under both, neither real prefix stays.
CARGO_HOME_DIR=${CARGO_HOME:-$HOME/.cargo}
export RUSTFLAGS="--remap-path-prefix=$HOME=/build-home --remap-path-prefix=$CARGO_HOME_DIR=/cargo --remap-path-prefix=$ROOT=/openskydive"
# Its own target dir: other RUSTFLAGS would rebuild the normal one.
export CARGO_TARGET_DIR="$OUT/target"
# shellcheck disable=SC2086
cargo build --locked --release --manifest-path "$ROOT/clients/Cargo.toml" -p openskydive-linux $FEATURES

echo "2/6 AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin"
install -m 0755 "$CARGO_TARGET_DIR/release/openskydive-linux" "$APPDIR/usr/bin/openskydive-linux"
install -m 0755 "$ROOT/clients/linux/packaging/AppRun" "$APPDIR/AppRun"
install -m 0644 "$ROOT/clients/linux/packaging/openskydive.desktop" "$APPDIR/openskydive.desktop"
install -m 0644 "$ROOT/clients/linux/packaging/openskydive.svg" "$APPDIR/openskydive.svg"

echo "3/6 standalone CPython"
tar -xzf "$(fetch "$PYTHON")" -C "$APPDIR"   # extracts python/

echo "4/6 brain and its pinned dependencies (wheels only)"
"$APPDIR/python/bin/python3" -I -m pip install --disable-pip-version-check --no-cache-dir --no-compile \
  --only-binary ':all:' --no-binary openskydive "$ROOT"
# No microphone package, no tests, no caches in the image.
find "$APPDIR/python" -name '__pycache__' -type d -prune -exec rm -rf {} +
# pip records where a local project came from (direct_url.json holds the
# checkout's file:// URL). Drop it, and its line in RECORD.
for f in "$APPDIR"/python/lib/python3*/site-packages/*.dist-info/direct_url.json; do
  [ -e "$f" ] || continue
  dist=$(dirname "$f")
  rm -f "$f"
  sed -i "\#^$(basename "$dist")/direct_url.json,#d" "$dist/RECORD"
done

echo "5/6 no build machine paths in what we ship"
SITE=$(echo "$APPDIR"/python/lib/python3*/site-packages)
OURS=("$APPDIR/usr" "$APPDIR/AppRun" "$APPDIR/openskydive.desktop" "$SITE/openskydive" "$SITE"/openskydive-*.dist-info)
LEAKS=$(grep -rlF --binary-files=text -e "$HOME" -e "$ROOT" "${OURS[@]}" || true)
if [ -n "$LEAKS" ]; then
  echo "build machine paths found in:" >&2
  echo "$LEAKS" >&2
  exit 1
fi
echo "clean: no $HOME or $ROOT in the client, the brain or its metadata"

echo "6/6 AppImage"
TOOL_PATH=$(fetch "$TOOL")
RUNTIME_PATH=$(fetch "$RUNTIME")
chmod +x "$TOOL_PATH"
# --appimage-extract-and-run: no FUSE needed on build machines.
ARCH=x86_64 "$TOOL_PATH" --appimage-extract-and-run --runtime-file "$RUNTIME_PATH" --no-appstream \
  "$APPDIR" "$OUT/OpenSkydive-x86_64.AppImage"
sha256sum "$OUT/OpenSkydive-x86_64.AppImage"
echo "built $OUT/OpenSkydive-x86_64.AppImage (not published)"
