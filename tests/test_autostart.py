from __future__ import annotations

from tts_app.autostart import autostart_command, autostart_command_matches, is_autostart_enabled


def test_autostart_command_match_detects_stale_path() -> None:
    command = autostart_command()
    assert autostart_command_matches(command) is True
    assert autostart_command_matches(command.upper()) is True
    assert autostart_command_matches(command.replace("--autostart", "--autostart")) is True
    assert autostart_command_matches(r"C:\OldFolder\TwitchTTS.exe --autostart") is False
    assert autostart_command_matches(None) is False
    assert autostart_command_matches("") is False


def test_is_autostart_enabled_safe_on_current_platform() -> None:
    assert isinstance(is_autostart_enabled(), bool)
