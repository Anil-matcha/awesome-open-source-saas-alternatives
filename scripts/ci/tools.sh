#!/bin/sh
# Install the pinned tools the CI gate (make ci) runs, into .tools/ in this
# checkout. Nothing global, nothing unpinned:
#   .tools/venv  ruff, mypy, pip-audit, zizmor from scripts/ci/requirements-tools.txt
#                (exact versions, every file checked against its SHA-256)
#   .tools/bin   gitleaks, actionlint, cargo-deny release binaries, each
#                checked against the SHA-256 below before it is unpacked
# Re-running is cheap: a stamp per tool skips what is already in place.
# macOS on Apple silicon and Linux x86_64 (the CI runners and dev Macs).
set -eu

ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
TOOLS="$ROOT/.tools"
BIN="$TOOLS/bin"
CACHE="$TOOLS/cache"
mkdir -p "$BIN" "$CACHE"

GITLEAKS_VERSION=8.30.1
ACTIONLINT_VERSION=1.7.12
CARGO_DENY_VERSION=0.22.1

case "$(uname -s)-$(uname -m)" in
  Darwin-arm64)
    GITLEAKS_ASSET="gitleaks_${GITLEAKS_VERSION}_darwin_arm64.tar.gz"
    GITLEAKS_SHA=b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5
    ACTIONLINT_ASSET="actionlint_${ACTIONLINT_VERSION}_darwin_arm64.tar.gz"
    ACTIONLINT_SHA=aba9ced2dee8d27fecca3dc7feb1a7f9a52caefa1eb46f3271ea66b6e0e6953f
    DENY_TRIPLE=aarch64-apple-darwin
    DENY_SHA=2afa2d672d2b2ee012835528d0c2acb73693ee973a8dc377db0e09d7d8dee9a2
    ;;
  Linux-x86_64)
    GITLEAKS_ASSET="gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz"
    GITLEAKS_SHA=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
    ACTIONLINT_ASSET="actionlint_${ACTIONLINT_VERSION}_linux_amd64.tar.gz"
    ACTIONLINT_SHA=8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8
    DENY_TRIPLE=x86_64-unknown-linux-musl
    DENY_SHA=13f7e825e9cb811c2f8de63f29b0f45851dfb53004029f0f2501af524728364d
    ;;
  *)
    echo "tools.sh: no pinned binaries for $(uname -s) $(uname -m) (macOS arm64 and Linux x86_64 only)" >&2
    exit 2
    ;;
esac

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

# fetch <url> <sha256> <file in cache>
fetch() {
  dst="$CACHE/$3"
  if [ ! -f "$dst" ] || [ "$(sha256_of "$dst")" != "$2" ]; then
    curl --fail --location --proto '=https' --silent --show-error -o "$dst.part" "$1"
    mv "$dst.part" "$dst"
  fi
  got=$(sha256_of "$dst")
  if [ "$got" != "$2" ]; then
    rm -f "$dst"
    echo "tools.sh: SHA-256 mismatch for $3 (got $got, want $2)" >&2
    exit 1
  fi
}

# binary <name> <version> <url> <sha256> <path of the binary inside the archive>
binary() {
  stamp="$BIN/.$1-$2"
  if [ -x "$BIN/$1" ] && [ -f "$stamp" ]; then return 0; fi
  archive=$(basename "$3")
  fetch "$3" "$4" "$archive"
  rm -rf "$CACHE/unpack"
  mkdir -p "$CACHE/unpack"
  tar -xzf "$CACHE/$archive" -C "$CACHE/unpack" "$5"
  mv "$CACHE/unpack/$5" "$BIN/$1"
  chmod 0755 "$BIN/$1"
  rm -rf "$CACHE/unpack" "$BIN/.$1-"*
  touch "$stamp"
  echo "installed $1 $2"
}

binary gitleaks "$GITLEAKS_VERSION" \
  "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/${GITLEAKS_ASSET}" \
  "$GITLEAKS_SHA" gitleaks
binary actionlint "$ACTIONLINT_VERSION" \
  "https://github.com/rhysd/actionlint/releases/download/v${ACTIONLINT_VERSION}/${ACTIONLINT_ASSET}" \
  "$ACTIONLINT_SHA" actionlint
binary cargo-deny "$CARGO_DENY_VERSION" \
  "https://github.com/EmbarkStudios/cargo-deny/releases/download/${CARGO_DENY_VERSION}/cargo-deny-${CARGO_DENY_VERSION}-${DENY_TRIPLE}.tar.gz" \
  "$DENY_SHA" "cargo-deny-${CARGO_DENY_VERSION}-${DENY_TRIPLE}/cargo-deny"

# Python tools: a venv of their own, hashes required.
REQS="$ROOT/scripts/ci/requirements-tools.txt"
VENV="$TOOLS/venv"
want=$(sha256_of "$REQS")
if [ ! -x "$VENV/bin/python" ] || [ "$(cat "$VENV/.reqs-sha256" 2>/dev/null || true)" != "$want" ]; then
  rm -rf "$VENV"
  if command -v uv >/dev/null 2>&1; then
    uv venv --quiet --python ">=3.11" "$VENV"
    uv pip install --quiet --python "$VENV/bin/python" --require-hashes --no-deps -r "$REQS"
  else
    "${PYTHON:-python3}" -m venv "$VENV"
    "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check --require-hashes --no-deps -r "$REQS"
  fi
  echo "$want" > "$VENV/.reqs-sha256"
  echo "installed the Python tools in .tools/venv"
fi
