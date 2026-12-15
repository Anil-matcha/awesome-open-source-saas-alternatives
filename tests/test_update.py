"""Built-in updates against a fake GitHub on 127.0.0.1 (tests/fake_github.py).

The client's host check is pointed at the fake through Feed.loopback, the
same test-only path the end-to-end script uses."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from fake_github import FakeGitHub, keygen, keys_json, manifest_for, sign, write_release  # noqa: E402
from openskydive import update  # noqa: E402
from openskydive.cli import build_parser, main  # noqa: E402
from openskydive.update import Feed, UpdateError  # noqa: E402

DMG = b"fake dmg bytes " * 1000


@pytest.fixture
def key(tmp_path):
    priv, pub = keygen()
    keys = tmp_path / "keys.json"
    keys.write_text(keys_json(pub))
    return priv, keys


@pytest.fixture
def feed_dir(tmp_path):
    d = tmp_path / "feed"
    d.mkdir()
    return d


@pytest.fixture
def gh(feed_dir):
    with FakeGitHub(feed_dir) as fake:
        yield fake


def feed(gh, keys) -> Feed:
    return Feed.loopback(gh.base, keys_file=keys)


def release(feed_dir, version, priv, **kw):
    return write_release(feed_dir, version, {"macos-arm64": DMG}, priv, **kw)


# ---------------------------------------------------------------- choosing
def test_newer_release_found(gh, feed_dir, key):
    priv, keys = key
    release(feed_dir, "0.2.0", priv)
    release(feed_dir, "0.3.0", priv, team_id="ABCDE12345")
    out = update.check("0.2.0", "macos-arm64", feed(gh, keys))
    assert out["status"] == "available"
    assert out["version"] == "0.3.0" and out["tag"] == "v0.3.0"
    assert out["asset"] == {
        "name": "OpenSkydive-macOS.dmg",
        "size": len(DMG),
        "sha256": hashlib.sha256(DMG).hexdigest(),
        "team_id": "ABCDE12345",
        "publisher": None,
    }
    assert out["notes_url"].endswith("/releases/tag/v0.3.0")


@pytest.mark.parametrize("kw", [{"draft": True}, {"prerelease": True}])
def test_draft_and_prerelease_ignored(gh, feed_dir, key, kw):
    priv, keys = key
    release(feed_dir, "0.9.0", priv, **kw)
    assert update.check("0.2.0", "macos-arm64", feed(gh, keys))["status"] == "up_to_date"


@pytest.mark.parametrize("version", ["0.2.0", "0.1.9", "0.0.1"])
def test_same_and_older_ignored(gh, feed_dir, key, version):
    priv, keys = key
    release(feed_dir, version, priv)
    assert update.check("0.2.0", "macos-arm64", feed(gh, keys))["status"] == "up_to_date"


def test_newest_of_several_picked_and_bad_tags_skipped(gh, feed_dir, key):
    priv, keys = key
    for v in ("0.3.0", "0.10.0", "0.4.1"):
        release(feed_dir, v, priv)
    listing = json.loads((feed_dir / "releases.json").read_text())
    listing.append(
        {
            "tag_name": "v9.0.0-beta",
            "draft": False,
            "prerelease": False,
            "assets": [{"name": "openskydive-update.json"}, {"name": "openskydive-update.json.sig"}],
        }
    )
    listing.append({"tag_name": "v8.0.0", "draft": False, "prerelease": False, "assets": []})  # no manifest
    (feed_dir / "releases.json").write_text(json.dumps(listing))
    assert update.check("0.2.0", "macos-arm64", feed(gh, keys))["version"] == "0.10.0"


def test_signed_manifest_cannot_downgrade(gh, feed_dir, key):
    """A release tagged newer whose signed manifest names an older version."""
    priv, keys = key
    old = (json.dumps(manifest_for("0.1.0", {"macos-arm64": DMG})) + "\n").encode()
    d = release(feed_dir, "0.3.0", priv, manifest=old)
    assert d.exists()
    with pytest.raises(UpdateError, match="v0.1.0, not v0.3.0"):
        update.check("0.2.0", "macos-arm64", feed(gh, keys))


def test_no_build_for_platform(gh, feed_dir, key):
    priv, keys = key
    release(feed_dir, "0.3.0", priv)
    out = update.check("0.2.0", "linux-x86_64", feed(gh, keys))
    assert out["status"] == "no_build"


# --------------------------------------------------------------- signature
def test_invalid_signature_refused(gh, feed_dir, key):
    priv, keys = key
    release(feed_dir, "0.3.0", priv, signature=b"bm90IGEgc2lnbmF0dXJl\n")
    with pytest.raises(UpdateError, match="signature is not readable"):
        update.check("0.2.0", "macos-arm64", feed(gh, keys))


def test_tampered_manifest_refused(gh, feed_dir, key):
    priv, keys = key
    d = release(feed_dir, "0.3.0", priv)
    m = (d / "openskydive-update.json").read_bytes()
    (d / "openskydive-update.json").write_bytes(m.replace(hashlib.sha256(DMG).hexdigest().encode(), b"0" * 64))
    with pytest.raises(UpdateError, match="not signed by OpenSkydive"):
        update.check("0.2.0", "macos-arm64", feed(gh, keys))


def test_wrong_key_refused(gh, feed_dir, key, tmp_path):
    priv, _ = key
    _, other_pub = keygen()
    other = tmp_path / "other.json"
    other.write_text(keys_json(other_pub))
    release(feed_dir, "0.3.0", priv)
    with pytest.raises(UpdateError, match="not signed by OpenSkydive"):
        update.check("0.2.0", "macos-arm64", feed(gh, other))


def test_rotated_keys_any_listed_key_verifies(gh, feed_dir, tmp_path):
    old_priv, old_pub = keygen()
    _, new_pub = keygen()
    keys = tmp_path / "k.json"
    keys.write_text(keys_json(new_pub, old_pub))
    release(feed_dir, "0.3.0", old_priv)
    assert update.check("0.2.0", "macos-arm64", feed(gh, keys))["status"] == "available"


@pytest.mark.parametrize("content", [None, json.dumps({"schema": 1, "keys": []})])
def test_empty_or_missing_key_list_means_no_verified_updates_and_no_request(gh, feed_dir, key, tmp_path, content):
    priv, _ = key
    release(feed_dir, "0.3.0", priv)
    keys = tmp_path / "none.json"
    if content is not None:
        keys.write_text(content)
    out = update.check("0.2.0", "macos-arm64", feed(gh, keys))
    assert out["status"] == "no_key"
    assert gh.requests == []  # nothing could be verified, so nothing was asked
    with pytest.raises(UpdateError, match="no update key"):
        update.download("0.2.0", tmp_path / "dl", "macos-arm64", feed(gh, keys))


def test_shipped_key_file_is_valid():
    assert isinstance(update.load_keys(), list)


def test_damaged_key_file_refused(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"schema": 1, "keys": [{"id": "x", "ed25519": "AAAA"}]}))
    with pytest.raises(UpdateError, match="not an Ed25519"):
        update.load_keys(bad)


# ----------------------------------------------------------------- manifest
def _m(**changes):
    m = manifest_for("0.3.0", {"macos-arm64": DMG})
    m.update(changes)
    return json.dumps(m).encode()


@pytest.mark.parametrize(
    "raw",
    [
        _m(schema=2),
        _m(version="0.3"),
        _m(tag="v0.3.1"),
        _m(extra=1),
        _m(assets={"macos-arm64": {"name": "../x.dmg", "sha256": "0" * 64, "size": 1, "team_id": None}}),
        _m(assets={"macos-arm64": {"name": "a.dmg", "sha256": "0" * 64, "size": 1, "team_id": None, "url": "x"}}),
        _m(assets={"macos-arm64": {"name": "a.dmg", "sha256": "0" * 64, "size": 0, "team_id": None}}),
        _m(assets={"macos-arm64": {"name": "a.dmg", "sha256": "0" * 64, "size": 1, "team_id": "bad"}}),
        _m(assets={"plan9": {"name": "a", "sha256": "0" * 64, "size": 1}}),
        b"not json",
    ],
)
def test_manifest_schema_is_strict(raw):
    with pytest.raises(UpdateError, match="manifest is not valid"):
        update.parse_manifest(raw)


# ---------------------------------------------------------------- download
def test_download_verifies_and_writes_only_into_folder(gh, feed_dir, key, tmp_path):
    priv, keys = key
    release(feed_dir, "0.3.0", priv)
    out_dir = tmp_path / "profile" / "updates"
    before = set(tmp_path.rglob("*"))
    seen = []
    out = update.download("0.2.0", out_dir, "macos-arm64", feed(gh, keys), progress=lambda g, t: seen.append(g))
    assert out["status"] == "downloaded"
    assert Path(out["path"]) == out_dir / "OpenSkydive-macOS.dmg"
    assert Path(out["path"]).read_bytes() == DMG
    assert seen[-1] == len(DMG)
    if sys.platform != "win32":  # Windows reports 0o777 for every directory; access there is by ACL
        assert oct(out_dir.stat().st_mode & 0o777) == "0o700"
    new = set(tmp_path.rglob("*")) - before
    assert all(p == out_dir.parent or out_dir in p.parents or p == out_dir for p in new), new
    assert sorted(p.name for p in out_dir.iterdir()) == ["OpenSkydive-macOS.dmg"]


def test_sha256_mismatch_refused_and_deleted(gh, feed_dir, key, tmp_path):
    priv, keys = key
    d = release(feed_dir, "0.3.0", priv)
    (d / "OpenSkydive-macOS.dmg").write_bytes(b"X" * len(DMG))  # same size, other bytes
    out_dir = tmp_path / "dl"
    with pytest.raises(UpdateError, match="SHA-256"):
        update.download("0.2.0", out_dir, "macos-arm64", feed(gh, keys))
    assert list(out_dir.iterdir()) == []


def test_size_over_cap_refused_and_deleted(gh, feed_dir, key, tmp_path):
    priv, keys = key
    d = release(feed_dir, "0.3.0", priv)
    (d / "OpenSkydive-macOS.dmg").write_bytes(DMG + b"more")
    out_dir = tmp_path / "dl"
    with pytest.raises(UpdateError, match="larger than the signed manifest"):
        update.download("0.2.0", out_dir, "macos-arm64", feed(gh, keys))
    assert list(out_dir.iterdir()) == []


def test_short_download_refused(gh, feed_dir, key, tmp_path):
    priv, keys = key
    d = release(feed_dir, "0.3.0", priv)
    (d / "OpenSkydive-macOS.dmg").write_bytes(DMG[:-10])
    with pytest.raises(UpdateError, match="stopped early"):
        update.download("0.2.0", tmp_path / "dl", "macos-arm64", feed(gh, keys))


def test_redirect_to_foreign_host_refused(gh, feed_dir, key, tmp_path):
    priv, keys = key
    release(feed_dir, "0.3.0", priv)
    gh.redirects["OpenSkydive-macOS.dmg"] = "http://127.0.0.2:9/evil.dmg"
    with pytest.raises(UpdateError, match="Refused a download from http://127.0.0.2:9"):
        update.download("0.2.0", tmp_path / "dl", "macos-arm64", feed(gh, keys))
    gh.redirects["OpenSkydive-macOS.dmg"] = "https://evil.example.com/x.dmg"
    with pytest.raises(UpdateError, match="evil.example.com"):
        update.download("0.2.0", tmp_path / "dl", "macos-arm64", feed(gh, keys))
    assert list((tmp_path / "dl").iterdir()) == []


def test_redirect_within_allowed_host_followed(gh, feed_dir, key, tmp_path):
    priv, keys = key
    d = release(feed_dir, "0.3.0", priv)
    (d / "moved.dmg").write_bytes(DMG)
    gh.redirects["OpenSkydive-macOS.dmg"] = f"{gh.base}/{update.FEED_REPO}/releases/download/v0.3.0/moved.dmg"
    assert update.download("0.2.0", tmp_path / "dl", "macos-arm64", feed(gh, keys))["status"] == "downloaded"


def test_timeout(gh, feed_dir, key):
    priv, keys = key
    release(feed_dir, "0.3.0", priv)
    gh.delay = 1.0
    with pytest.raises(UpdateError, match="did not answer"):
        update.check("0.2.0", "macos-arm64", feed(gh, keys), timeout=0.2)


def test_requests_carry_no_cookies_auth_or_body(gh, feed_dir, key, tmp_path, monkeypatch):
    priv, keys = key
    release(feed_dir, "0.3.0", priv)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_should_never_be_sent")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    update.download("0.2.0", tmp_path / "dl", "macos-arm64", feed(gh, keys))
    assert len(gh.requests) == 4  # releases, manifest, signature, installer
    for method, _path, headers, body in gh.requests:
        assert method == "GET" and body == 0
        assert {h.lower() for h in headers} == {"host", "accept", "user-agent"}, headers
        assert headers["User-Agent"] == "OpenSkydive-update-check"
    assert gh.requests[0][1] == f"/api/repos/{update.FEED_REPO}/releases?per_page=20"


# ------------------------------------------------------------- allow-list
@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/x",
        "https://github.com.evil.com/x",
        "https://user:pw" + "@github.com/x",  # userinfo
        "https://evil.com/x",
        "ftp://github.com/x",
        "https://raw.githubusercontent.com/x",
    ],
)
def test_real_feed_allows_only_github_https(url):
    with pytest.raises(UpdateError, match="Refused"):
        Feed().check_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/a",
        "https://api.github.com/a",
        "https://objects.githubusercontent.com/a",
        "https://release-assets.githubusercontent.com/a",
    ],
)
def test_real_feed_github_hosts_ok(url):
    Feed().check_url(url)


@pytest.mark.parametrize(
    "base", ["http://10.0.0.1:80", "https://127.0.0.1:443", "http://127.0.0.1", "http://evil.com:80"]
)
def test_test_feed_only_on_loopback(base):
    with pytest.raises(UpdateError):
        Feed.loopback(base)


def test_default_feed_is_github_and_test_env_needs_loopback():
    assert update.default_feed({}) == Feed()
    with pytest.raises(UpdateError):
        update.default_feed({update.TEST_FEED_ENV: "http://example.com:80"})
    f = update.default_feed({update.TEST_FEED_ENV: "http://127.0.0.1:4000"})
    assert f.keys_file is None  # the test feed still uses the shipped keys unless a test key file is named


def test_versions():
    assert update.parse_version("1.2.3") == (1, 2, 3)
    for bad in ("1.2", "01.2.3", "1.2.3-rc1", "v1.2.3", ""):
        with pytest.raises(UpdateError):
            update.parse_version(bad)
    assert update.tag_version("v0.10.0") > update.tag_version("v0.9.9")
    assert update.platform_id("Darwin", "arm64") == "macos-arm64"
    assert update.platform_id("Darwin", "x86_64") == "darwin-x86_64"


# --------------------------------------------------------------------- CLI
def test_cli_check_and_download_json(gh, feed_dir, key, tmp_path, monkeypatch, capsys):
    priv, keys = key
    release(feed_dir, "0.3.0", priv)
    monkeypatch.setenv(update.TEST_FEED_ENV, gh.base)
    monkeypatch.setenv(update.TEST_KEYS_ENV, str(keys))
    assert main(["update", "check", "--json", "--current", "0.2.0", "--platform", "macos-arm64"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "available" and out["version"] == "0.3.0"
    dl = tmp_path / "dl"
    assert (
        main(
            [
                "update",
                "download",
                "--json",
                "--current",
                "0.2.0",
                "--platform",
                "macos-arm64",
                "--to",
                str(dl),
                "--progress",
            ]
        )
        == 0
    )
    cap = capsys.readouterr()
    out = json.loads(cap.out)
    assert out["status"] == "downloaded" and Path(out["path"]).read_bytes() == DMG
    assert json.loads(cap.err.strip().splitlines()[-1]) == {"progress": len(DMG), "total": len(DMG)}


def test_cli_error_is_json_with_exit_1(gh, feed_dir, key, monkeypatch, capsys):
    priv, keys = key
    release(feed_dir, "0.3.0", priv, signature=sign(keygen()[0], b"other"))
    monkeypatch.setenv(update.TEST_FEED_ENV, gh.base)
    monkeypatch.setenv(update.TEST_KEYS_ENV, str(keys))
    assert main(["update", "check", "--json", "--current", "0.2.0", "--platform", "macos-arm64"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "error" and "not signed" in out["error"]


def test_cli_parser_has_update():
    args = build_parser().parse_args(["update", "download", "--to", "x", "--json"])
    assert args.update_cmd == "download" and args.json


def test_check_makes_no_request_without_being_called(monkeypatch):
    """Building the CLI (what every other command does) never touches the network."""
    calls = []
    monkeypatch.setattr(update.http.client.HTTPSConnection, "connect", lambda self: calls.append(1))
    monkeypatch.setattr(update.http.client.HTTPConnection, "connect", lambda self: calls.append(1))
    build_parser().parse_args(["doctor"])
    assert calls == []
    assert os.environ.get(update.TEST_FEED_ENV) is None
