#!/bin/sh
# Print the SHA-1 of a stable, self-signed code signing identity for local
# builds, creating it on first use.
#
# Why: an ad-hoc signature changes with every build, and macOS ties Screen
# Recording, Accessibility, Input Monitoring and Microphone grants to it, so
# each rebuild silently drops them (the switch in System Settings still shows
# "on" for the old build). Signed with a fixed certificate, the designated
# requirement becomes "identifier + certificate" and grants survive rebuilds.
#
# The identity lives in its own keychain, never in the login keychain, and
# never leaves this Mac. codesign may use its key without a prompt; any other
# program needs the keychain password, which is kept in a file only your user
# account can read (mode 600, in Application Support below), so a program
# running as you can read it too. It is not a Developer ID: builds signed with
# it run only here. Remove it with:
#   security delete-keychain ~/Library/Keychains/openskydive-signing.keychain-db
#   rm "$HOME/Library/Application Support/OpenSkydive/signing-keychain.pass"
set -eu

NAME="OpenSkydive Local Signing"
KC="$HOME/Library/Keychains/openskydive-signing.keychain-db"
SUPPORT="$HOME/Library/Application Support/OpenSkydive"
PASSFILE="$SUPPORT/signing-keychain.pass"

identity() { security find-certificate -c "$NAME" -Z "$KC" 2>/dev/null | awk '/SHA-1/{print $3; exit}'; }

if [ -f "$KC" ] && [ -f "$PASSFILE" ]; then
  security unlock-keychain -p "$(cat "$PASSFILE")" "$KC"
  id="$(identity)"
  if [ -n "$id" ]; then echo "$id"; exit 0; fi
fi
[ ! -f "$KC" ] || { echo "error: $KC exists but its password file or identity is missing; delete it to start over" >&2; exit 1; }

command -v openssl >/dev/null 2>&1 || { echo "error: openssl is needed to create the local signing identity" >&2; exit 1; }
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cat > "$WORK/cs.cnf" <<EOF
[req]
distinguished_name=dn
x509_extensions=ext
prompt=no
[dn]
CN=$NAME
[ext]
basicConstraints=critical,CA:false
keyUsage=critical,digitalSignature
extendedKeyUsage=critical,codeSigning
EOF
openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -config "$WORK/cs.cnf" \
  -keyout "$WORK/key.pem" -out "$WORK/cert.pem" 2>/dev/null
P12PASS="$(openssl rand -hex 16)"
# OpenSSL 3 needs -legacy for a PKCS#12 that `security import` can read; LibreSSL has no such flag.
openssl pkcs12 -export -legacy -inkey "$WORK/key.pem" -in "$WORK/cert.pem" -name "$NAME" \
    -out "$WORK/id.p12" -passout "pass:$P12PASS" 2>/dev/null \
  || openssl pkcs12 -export -inkey "$WORK/key.pem" -in "$WORK/cert.pem" -name "$NAME" \
    -out "$WORK/id.p12" -passout "pass:$P12PASS"

mkdir -p "$SUPPORT"
( umask 077; openssl rand -hex 24 > "$PASSFILE" )
KCPASS="$(cat "$PASSFILE")"
security create-keychain -p "$KCPASS" "$KC"
security set-keychain-settings "$KC"  # no auto-lock timeout
security unlock-keychain -p "$KCPASS" "$KC"
security import "$WORK/id.p12" -k "$KC" -P "$P12PASS" -T /usr/bin/codesign >/dev/null
# Let codesign use the key without a dialog.
security set-key-partition-list -S apple-tool:,apple: -s -k "$KCPASS" "$KC" >/dev/null
echo "    created the local signing identity \"$NAME\" in $KC" >&2
identity
