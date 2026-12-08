"""Unit tests for configurable 3270 keymap normalization and legend."""

from omf.runtime.terminal.app import _first_token
from omf.runtime.terminal.keymap import (
    aid_for,
    default_keymap,
    legend,
    lookup_action,
    merge_keymap,
    validate_keymap,
)


def test_defaults_cover_enter_pf_and_quit():
    keymap = default_keymap()
    assert lookup_action(keymap, "enter") == "enter"
    assert lookup_action(keymap, "f3") == "pf3"
    assert lookup_action(keymap, "escape") == "pf3"
    assert lookup_action(keymap, "pageup") == "pf7"
    assert lookup_action(keymap, "pagedown") == "pf8"
    assert lookup_action(keymap, "tab") == "field_next"
    assert lookup_action(keymap, "ctrl+c") == "local_quit"
    assert aid_for("enter") == b"\x7d"
    assert aid_for("pf3") == b"\xf3"
    assert validate_keymap(keymap) == []


def test_remap_changes_lookup_and_legend():
    keymap = merge_keymap({"pf3": ["ctrl+q"], "enter": ["ctrl+e"]})
    assert lookup_action(keymap, "ctrl+q") == "pf3"
    assert lookup_action(keymap, "f3") is None
    assert lookup_action(keymap, "ctrl+e") == "enter"
    text = legend(keymap, profile="lab")
    assert "ctrl+q" in text
    assert "ctrl+e" in text
    assert "profile=lab" in text
    assert "PF3=f3" not in text


def test_unmapped_key_is_not_silently_an_action():
    assert lookup_action(default_keymap(), "ctrl+shift+z") is None


def test_empty_map_name_is_not_a_token():
    assert _first_token("") == ""
    assert _first_token("   ") == ""
    assert _first_token("COSGN0A EXTRA") == "COSGN0A"


def test_duplicate_physical_key_is_invalid():
    keymap = merge_keymap({"enter": ["f3"], "pf3": ["f3"]})
    issues = validate_keymap(keymap)
    assert any("f3" in issue for issue in issues)
