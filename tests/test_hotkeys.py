from __future__ import annotations

from tts_app.hotkeys import (
    hotkey_binding_error,
    parse_hotkey,
    parse_hotkey_bindings,
)


def test_parse_hotkey_plus_variants() -> None:
    assert parse_hotkey("ctrl++") == parse_hotkey("ctrl+plus")
    assert parse_hotkey("ctrl++") is not None
    assert parse_hotkey("+") == parse_hotkey("plus")
    assert parse_hotkey("ctrl+") is None
    assert parse_hotkey("ctrl+bad") is None


def test_hotkey_binding_validation_rules() -> None:
    assert hotkey_binding_error("") is None
    for allowed in ("kp_5", "num3", "f9", "F24", "ctrl+alt+k", "ctrl++", "shift+a"):
        assert hotkey_binding_error(allowed) is None, allowed
    for forbidden in ("a", "space", "enter", "5", "left"):
        error = hotkey_binding_error(forbidden)
        assert error is not None
        assert "модификатор" in error
    assert "не понимаю" in (hotkey_binding_error("ctrl+bad") or "")


def test_parse_hotkey_bindings_skips_legacy_bare_key_with_warning() -> None:
    parsed, errors = parse_hotkey_bindings(
        {"start": "a", "stop": "kp_6", "skip": "ctrl+alt+k"}
    )
    assert [item[0] for item in parsed] == ["stop", "skip"]
    assert [item[1] for item in parsed] == ["kp_6", "ctrl+alt+k"]
    assert len(errors) == 1
    assert "«a»" in errors[0] and "пропущено" in errors[0]
