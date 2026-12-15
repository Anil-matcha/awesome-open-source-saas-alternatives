"""The monorepo migration (scripts/migrate_monorepo.py) still fits the tree:
every move has its source and a free destination, and every path edit finds
its file and its text. A failure here means a change touched a path the
migration rewrites: update the script's MOVES or EDITS with it."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "migrate_monorepo.py"


def load():
    if not SCRIPT.is_file():
        pytest.skip("migration script not in this tree")
    spec = importlib.util.spec_from_file_location("migrate_monorepo", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not (ROOT / mod.MOVES[0][0]).exists():
        pytest.skip("already migrated")
    return mod


def before_move(mod, rel: str) -> str:
    for src, dst in mod.MOVES:
        if rel.startswith(dst + "/"):
            return src + rel[len(dst) :]
    return rel


def test_moves_are_possible():
    mod = load()
    assert mod.plan_problems(ROOT) == []


def test_every_edit_finds_its_file_and_text():
    mod = load()
    missing = []
    for rel, old, new in mod.EDITS:
        p = ROOT / before_move(mod, rel)
        if not p.is_file():
            missing.append(f"{rel}: no file")
        elif old not in p.read_text(encoding="utf-8"):
            missing.append(f"{rel}: {old!r}")
        assert old != new, rel
    assert not missing, missing
