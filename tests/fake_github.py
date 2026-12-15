"""A fake GitHub releases feed on 127.0.0.1, for update tests only.

Used by tests/test_update.py and app/scripts/e2e_update.sh. Stdlib plus
`cryptography` (already pinned). Listens on loopback only.

    python3 tests/fake_github.py release --dir D --version 0.3.0 --asset macos-arm64=PATH --key KEY.b64 [--team-id X]
    python3 tests/fake_github.py keygen --private KEY.b64 --public KEYS.json
    python3 tests/fake_github.py serve --dir D --port-file F

Layout of D: releases.json (the API answer) and <tag>/<name> for each file.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from openskydive.update import FEED_REPO as REPO  # the one place the feed repo is named

MANIFEST = "openskydive-update.json"
NAMES = {
    "macos-arm64": "OpenSkydive-macOS.dmg",
    "windows-x64": "OpenSkydive-windows-x64.msi",
    "linux-x86_64": "OpenSkydive-linux-x86_64.AppImage",
}


# ------------------------------------------------------------------ signing
def keygen() -> tuple[bytes, bytes]:
    """(private raw 32 bytes, public raw 32 bytes)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    k = Ed25519PrivateKey.generate()
    raw = serialization.Encoding.Raw
    priv = k.private_bytes(raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    return priv, k.public_key().public_bytes(raw, serialization.PublicFormat.Raw)


def sign(private_raw: bytes, data: bytes) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    return base64.b64encode(Ed25519PrivateKey.from_private_bytes(private_raw).sign(data)) + b"\n"


def keys_json(*public_raw: bytes) -> str:
    return json.dumps(
        {
            "schema": 1,
            "keys": [{"id": f"test-{i}", "ed25519": base64.b64encode(k).decode()} for i, k in enumerate(public_raw)],
        },
        indent=2,
    )


def manifest_for(version: str, files: dict[str, bytes], team_id: str | None = None) -> dict:
    assets = {}
    for plat, data in files.items():
        a = {"name": NAMES[plat], "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        if plat == "macos-arm64":
            a["team_id"] = team_id
        if plat == "windows-x64":
            a["publisher"] = None
        assets[plat] = a
    return {
        "schema": 1,
        "version": version,
        "tag": f"v{version}",
        "published": "2026-12-20T10:00:00Z",
        "notes_url": f"https://github.com/{REPO}/releases/tag/v{version}",
        "assets": assets,
    }


def write_release(
    root: Path,
    version: str,
    files: dict[str, bytes],
    private_raw: bytes | None,
    team_id: str | None = None,
    draft: bool = False,
    prerelease: bool = False,
    manifest: bytes | None = None,
    signature: bytes | None = None,
) -> Path:
    """Add one release to the feed in `root`. Returns its folder."""
    tag = f"v{version}"
    d = root / tag
    d.mkdir(parents=True, exist_ok=True)
    for plat, data in files.items():
        (d / NAMES[plat]).write_bytes(data)
    if manifest is None:
        manifest = (json.dumps(manifest_for(version, files, team_id), indent=2) + "\n").encode()
    (d / MANIFEST).write_bytes(manifest)
    if signature is None and private_raw is not None:
        signature = sign(private_raw, manifest)
    if signature is not None:
        (d / (MANIFEST + ".sig")).write_bytes(signature)
    listing = root / "releases.json"
    releases = json.loads(listing.read_text()) if listing.exists() else []
    releases = [r for r in releases if r["tag_name"] != tag]
    releases.insert(
        0,
        {
            "tag_name": tag,
            "draft": draft,
            "prerelease": prerelease,
            "assets": [{"name": p.name} for p in sorted(d.iterdir())],
        },
    )
    listing.write_text(json.dumps(releases, indent=2))
    return d


# ------------------------------------------------------------------- server
class FakeGitHub:
    """Serves `root` on 127.0.0.1. `requests` records (method, path, headers, body length)."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.requests: list[tuple[str, str, dict, int]] = []
        self.redirects: dict[str, str] = {}  # file name -> Location
        self.delay = 0.0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):  # quiet
                pass

            def do_GET(self):
                n = int(self.headers.get("Content-Length") or 0)
                outer.requests.append(("GET", self.path, dict(self.headers.items()), n))
                if outer.delay:
                    time.sleep(outer.delay)
                path = urlsplit(self.path).path
                if path == f"/api/repos/{REPO}/releases":
                    f = outer.root / "releases.json"
                    return self._send(f.read_bytes() if f.exists() else b"[]", "application/json")
                prefix = f"/{REPO}/releases/download/"
                if path.startswith(prefix):
                    tag, _, name = path[len(prefix) :].partition("/")
                    if name in outer.redirects:
                        self.send_response(302)
                        self.send_header("Location", outer.redirects[name])
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    f = outer.root / tag / name
                    if "/" not in name and ".." not in tag and f.is_file():
                        return self._send(f.read_bytes(), "application/octet-stream")
                self._send(b"not found", "text/plain", 404)

            def _send(self, body: bytes, ctype: str, code: int = 200):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


# ---------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="fake_github")
    sub = p.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen")
    k.add_argument("--private", required=True)
    k.add_argument("--public", required=True, help="keys file in update_keys.json format")
    r = sub.add_parser("release")
    r.add_argument("--dir", required=True)
    r.add_argument("--version", required=True)
    r.add_argument("--asset", action="append", default=[], metavar="PLATFORM=PATH")
    r.add_argument("--key", required=True, help="private key file from keygen")
    r.add_argument("--team-id")
    s = sub.add_parser("serve")
    s.add_argument("--dir", required=True)
    s.add_argument("--port-file", required=True)
    a = p.parse_args(argv)
    if a.cmd == "keygen":
        priv, pub = keygen()
        Path(a.private).write_bytes(base64.b64encode(priv))
        Path(a.public).write_text(keys_json(pub))
        return 0
    if a.cmd == "release":
        files = {}
        for spec in a.asset:
            plat, _, path = spec.partition("=")
            files[plat] = Path(path).read_bytes()
        priv = base64.b64decode(Path(a.key).read_bytes())
        print(write_release(Path(a.dir), a.version, files, priv, team_id=a.team_id))
        return 0
    with FakeGitHub(Path(a.dir)) as fake:
        Path(a.port_file).write_text(str(fake.port))
        print(f"fake GitHub on {fake.base}", flush=True)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    sys.exit(main())
