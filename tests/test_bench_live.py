"""Offline regressions for FixtureApp benchmark setup (no Mac, capture, or input)."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from openskydive import bench_live
from openskydive.commands import Command, parse_all
from openskydive.config import Config


class StubProcess:
    def __init__(self, output=b"", returncode=0):
        self.output = output
        self.returncode = returncode

    async def communicate(self):
        return self.output, b""

    async def wait(self):
        return self.returncode


def make_bench(tmp_path):
    return bench_live.Bench(
        Config(), openskydive=tmp_path / "openskydive", fixture=tmp_path / "fixture", out_dir=tmp_path
    )


def test_calibration_uses_target_crop_only_for_scripts(monkeypatch, tmp_path):
    calls = []

    async def subprocess(_binary, subcommand, *args, **_kwargs):
        calls.append((subcommand, *args))
        if subcommand == "locate":
            ident = args[args.index("--id") + 1]
            positions = {"search-field": (b"1000 565", b"42 54"), "result-2": (b"940 623", b"28 151")}
            return StubProcess(positions[ident]["--in-app-frame" in args])
        if subcommand == "read":
            assert args == ("--app", "FixtureApp", "--id", "result-label")
            return StubProcess(bench_live.EXPECT_SEARCH.encode())
        return StubProcess()

    monkeypatch.setattr(bench_live.asyncio, "create_subprocess_exec", subprocess)
    monkeypatch.setattr(bench_live.asyncio, "sleep", AsyncMock())
    bench = make_bench(tmp_path)
    monkeypatch.setattr(bench, "fixture_up", AsyncMock())

    scripts = asyncio.run(bench.calibrate())
    # The preparatory local operation still uses display pixels.
    assert [call for call in calls if call[0] == "act"] == [
        ("act", "--mode", "background", "--app", "FixtureApp", "click 1000 565", 'type "Jev"', "press enter")
    ]
    assert all(call[1:3] == ("--app", "FixtureApp") for call in calls if call[0] == "locate")
    commands = [parse_all(script, width=436, height=356) for script in scripts]
    assert all(isinstance(command, Command) for turn in commands for command in turn)
    assert [turn[0].raw for turn in commands] == ["click 42 54", "click 28 151"]


@pytest.mark.parametrize(("output", "returncode"), [(b"", 1), (b"not coords", 0), (b"11 23", 1)])
def test_calibration_does_not_act_without_valid_lookup(monkeypatch, tmp_path, output, returncode):
    calls = []

    async def subprocess(_binary, subcommand, *_args, **_kwargs):
        calls.append(subcommand)
        return StubProcess(output, returncode)

    monkeypatch.setattr(bench_live.asyncio, "create_subprocess_exec", subprocess)
    monkeypatch.setattr(bench_live.asyncio, "sleep", AsyncMock())
    bench = make_bench(tmp_path)
    monkeypatch.setattr(bench, "fixture_up", AsyncMock())

    with pytest.raises(RuntimeError, match="calibration failed"):
        asyncio.run(bench.calibrate())
    assert "act" not in calls


def test_calibration_reports_failed_fixture_preparation(monkeypatch, tmp_path):
    calls = []

    async def subprocess(_binary, subcommand, *_args, **_kwargs):
        calls.append(subcommand)
        return StubProcess(b"1000 565") if subcommand == "locate" else StubProcess(returncode=1)

    monkeypatch.setattr(bench_live.asyncio, "create_subprocess_exec", subprocess)
    monkeypatch.setattr(bench_live.asyncio, "sleep", AsyncMock())
    bench = make_bench(tmp_path)
    monkeypatch.setattr(bench, "fixture_up", AsyncMock())

    with pytest.raises(RuntimeError, match="could not prepare FixtureApp"):
        asyncio.run(bench.calibrate())
    assert calls == ["locate", "act"]


def test_calibration_requires_fixture_readback_even_after_zero_exit(monkeypatch, tmp_path):
    calls = []

    async def subprocess(_binary, subcommand, *args, **_kwargs):
        calls.append((subcommand, *args))
        if subcommand == "locate":
            return StubProcess(b"1000 565")
        if subcommand == "act":
            # The native act prints individual command failures but exits zero.
            return StubProcess(b"  FAIL press enter  via=ax error=not handled")
        return StubProcess(b"No search yet")

    monkeypatch.setattr(bench_live.asyncio, "create_subprocess_exec", subprocess)
    monkeypatch.setattr(bench_live.asyncio, "sleep", AsyncMock())
    bench = make_bench(tmp_path)
    monkeypatch.setattr(bench, "fixture_up", AsyncMock())

    with pytest.raises(RuntimeError, match="FixtureApp did not show"):
        asyncio.run(bench.calibrate())
    assert [call[0] for call in calls] == ["locate", "act", "read"]


@pytest.mark.parametrize("override", [False, True])
def test_bench_picks_bundled_native_client_or_override(monkeypatch, tmp_path, override):
    from openskydive.cli import build_parser

    root = tmp_path / "repo"
    monkeypatch.setattr(bench_live, "__file__", str(root / "src/openskydive/bench_live.py"))
    build = root / "app/build"
    build.mkdir(parents=True)
    (build / "FixtureApp.app").mkdir()
    # Spelled as one path so the public export renames it with the default.
    expected = tmp_path / "chosen-client" if override else root / "app/build/openskydive-client"
    expected.touch()
    argv = ["bench", "live", "--wav", "synthetic.wav", "--out-dir", str(tmp_path)]
    if override:
        argv.extend(["--openskydive", str(expected)])
    args = build_parser().parse_args(argv)
    monkeypatch.setattr(bench_live, "read_wav", lambda _path: (b"\x00\x00" * 480, 24000))

    class NativeClientSelected(Exception):
        pass

    def bench(_cfg, *, openskydive: Path, fixture, out_dir):
        assert openskydive == expected
        assert fixture == build / "FixtureApp.app"
        raise NativeClientSelected

    monkeypatch.setattr(bench_live, "Bench", bench)
    with pytest.raises(NativeClientSelected):
        asyncio.run(bench_live.bench_live(args, Config()))
