"""A TOML value must match the field it sets.

tomllib keeps strings, numbers and booleans apart, so without a check a
quoted number is stored as a str and only crashes where it is used, far from
the config file that caused it.
"""

import pytest

from openskydive.config import load_config


def write(tmp_path, text: str):
    path = tmp_path / "openskydive.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_quoted_number_is_rejected_at_load_time(tmp_path):
    # Before: cfg.max_turns == "6" and the brain dies in range(max_turns + 1)
    # with 'can only concatenate str (not "int") to str'.
    with pytest.raises(ValueError, match="max_turns"):
        load_config(write(tmp_path, 'max_turns = "6"\n'))


def test_string_for_a_list_field_is_rejected(tmp_path):
    # Before: the string is iterated character by character as bundle ids.
    with pytest.raises(ValueError, match="exclude_bundle_ids"):
        load_config(write(tmp_path, 'exclude_bundle_ids = "com.apple.Safari"\n'))


def test_string_for_a_boolean_field_is_rejected(tmp_path):
    # Before: "false" is a truthy string, so the setting silently did nothing.
    with pytest.raises(ValueError, match="dry_run"):
        load_config(write(tmp_path, 'dry_run = "false"\n'))


def test_boolean_for_an_integer_field_is_rejected(tmp_path):
    # bool is an int subclass, but max_turns = true is a mistake, not 1.
    with pytest.raises(ValueError, match="max_turns"):
        load_config(write(tmp_path, "max_turns = true\n"))


def test_integer_is_accepted_for_a_float_field(tmp_path):
    # TOML users write fps = 4, not 4.0; keep that working, as a float.
    cfg = load_config(write(tmp_path, "fps = 4\n"))
    assert cfg.fps == 4.0 and isinstance(cfg.fps, float)


def test_valid_values_still_load(tmp_path):
    cfg = load_config(
        write(
            tmp_path,
            'provider = "fake:demo"\nmax_turns = 3\nfps = 2.5\ndry_run = false\n'
            'exclude_bundle_ids = ["com.apple.Safari"]\n',
        )
    )
    assert (cfg.provider, cfg.max_turns, cfg.fps, cfg.dry_run, cfg.exclude_bundle_ids) == (
        "fake:demo",
        3,
        2.5,
        False,
        ["com.apple.Safari"],
    )
