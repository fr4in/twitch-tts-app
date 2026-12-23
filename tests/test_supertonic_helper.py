from __future__ import annotations

from tts_app.tts.supertonic_helper import _strip_emojis


def test_strip_emojis_preserves_regular_text() -> None:
    assert _strip_emojis("привет мир") == "привет мир"
    assert _strip_emojis("a😀b🔥c") == "abc"
    assert _strip_emojis("x🇷🇺y") == "xy"
