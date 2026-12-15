import json
import os

from openskydive.cli import main


def test_replay_selects_latest_app_session_by_modification_time(tmp_path, capsys):
    old = tmp_path / "z-older.jsonl"
    new = tmp_path / "a-newer.jsonl"
    for path, summary, mtime_ns in (
        (old, "old run", 1_700_000_000_000_000_000),
        (new, "new run", 1_700_000_001_000_000_000),
    ):
        path.write_text(
            json.dumps({"type": "run_done", "t": 1.0, "status": "done", "summary": summary}) + "\n", encoding="utf-8"
        )
        os.utime(path, ns=(mtime_ns, mtime_ns))
    assert main(["replay", str(tmp_path)]) == 0
    assert "new run" in capsys.readouterr().out


def test_replay_ignores_directories_with_jsonl_suffix(tmp_path, capsys):
    (tmp_path / "archive.jsonl").mkdir()
    assert main(["replay", str(tmp_path)]) == 1
    assert "no runs" in capsys.readouterr().out
