"""Source-level assertions on RuntimeInspectorServer.gd.

The addon GDScript can't run under pytest, so we assert on its source to lock
in behaviour that the MCP server depends on.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_INSPECTOR = ROOT / "addon" / "godot_loop" / "RuntimeInspectorServer.gd"


def test_query_depth_accepts_zero_as_explicit_root_only_depth() -> None:
    source = RUNTIME_INSPECTOR.read_text()
    query_depth = source.split("func _query_depth", 1)[1].split("\n\n", 1)[0]

    assert "raw.is_valid_int()" in query_depth
    assert "parsed < 0" in query_depth
    assert "parsed <= 0" not in query_depth


def test_key_input_sets_unicode_from_payload_or_derived() -> None:
    """BOU-1636: the 'key' input handler must set InputEventKey.unicode so text
    controls (LineEdit/TextEdit) actually insert characters."""
    source = RUNTIME_INSPECTOR.read_text()
    handler = source.split('"key":', 1)[1].split("event = key", 1)[0]

    # Honours an explicit unicode from the payload (how type_text drives entry)…
    assert 'payload.get("unicode"' in handler
    # …and falls back to deriving it when not provided.
    assert "_derive_unicode(" in handler
    assert "key.unicode = " in handler


def test_derive_unicode_maps_printable_keycodes_only() -> None:
    """_derive_unicode returns a codepoint for printable ASCII keycodes and 0
    for non-printable keys (Enter/arrows), with letters defaulting to lowercase
    unless shift is held."""
    source = RUNTIME_INSPECTOR.read_text()
    assert "func _derive_unicode(keycode: int, shift: bool) -> int:" in source
    body = source.split("func _derive_unicode(keycode: int, shift: bool) -> int:", 1)[1].split(
        "\n\n", 1
    )[0]

    # Outside printable ASCII → no character inserted.
    assert "keycode < 32 or keycode > 126" in body
    assert "return 0" in body
    # Letters: lowercase by default (+32), uppercase when shift held.
    assert "keycode >= KEY_A and keycode <= KEY_Z" in body
    assert "keycode if shift else keycode + 32" in body
