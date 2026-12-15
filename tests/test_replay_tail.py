import json

import pytest

from openskydive.cli import main
from openskydive.clock import ActionTiming
from openskydive.telemetry import read_run


def log_lines(*events: dict) -> str:
    return "".join(json.dumps(event) + "\n" for event in events)


@pytest.mark.parametrize(
    "tail",
    [b'{"type": "run_done", "summary": "truncated', b'{"type": "run_done", "summary": "\xe2\x82'],
    ids=["incomplete-json", "incomplete-utf8"],
)
def test_replay_shows_timings_before_an_incomplete_final_record(tmp_path, capsys, tail):
    path = tmp_path / "interrupted.jsonl"
    timing = ActionTiming(1, 1, 'say "hello"', frame_t=0.0, dispatched_t=0.4)
    path.write_bytes(
        log_lines(
            {"t": 0, "type": "session", "provider": "fake:offline"},
            {"t": 0.4, "type": "timing", **timing.to_dict()},
        ).encode()
        + tail
    )

    assert main(["replay", str(path)]) == 1
    captured = capsys.readouterr()
    assert "provider=fake:offline" in captured.out
    assert 'say "hello"' in captured.out and "400" in captured.out
    assert "line 3" in captured.err and "showing complete records only" in captured.err


@pytest.mark.parametrize(
    "tail",
    [
        b'{"type": "run_done"\n',
        b'["not an event"]\n',
        b'{"type": "unclosed"\n{"type": "session"}\n',
        b'{"type": "run_done", "summary": "\xe2\x82\n',
        b"\xff",
    ],
    ids=["invalid-terminated-tail", "not-an-object", "invalid-interior-record", "terminated-utf8", "invalid-utf8"],
)
def test_replay_reports_other_malformed_records_without_a_traceback(tmp_path, capsys, tail):
    path = tmp_path / "corrupt.jsonl"
    path.write_bytes(log_lines({"type": "session"}).encode() + tail)

    assert main(["replay", str(path)]) == 1
    captured = capsys.readouterr()
    assert "line 2" in captured.err and "cannot replay" in captured.err
    assert not captured.out


def test_replay_accepts_a_valid_final_record_without_newline(tmp_path, capsys):
    path = tmp_path / "complete.jsonl"
    path.write_text('{"t":1,"type":"run_done","status":"done","summary":"complete"}', encoding="utf-8")

    assert main(["replay", str(path)]) == 0
    captured = capsys.readouterr()
    assert "done: complete" in captured.out
    assert not captured.err


def test_read_run_remains_strict_for_benchmark_callers(tmp_path):
    path = tmp_path / "partial.jsonl"
    path.write_text(log_lines({"type": "session"}) + '{"type":', encoding="utf-8")

    with pytest.raises(ValueError, match="line 2"):
        read_run(path)
