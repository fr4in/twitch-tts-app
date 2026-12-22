"""Автозапуск приложения при входе в Windows (HKCU\\...\\Run, без прав админа)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from . import paths

APP_NAME = "TwitchTTS"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}" --autostart'
    python = Path(sys.executable).resolve()
    pythonw = python.with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else python
    return f'"{launcher}" "{paths.BASE_DIR / "main.py"}" --autostart'


def autostart_command_matches(value: object) -> bool:
    return str(value or "").strip().casefold() == autostart_command().strip().casefold()


def is_autostart_enabled() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            try:
                value, _kind = winreg.QueryValueEx(key, APP_NAME)
            except FileNotFoundError:
                return False
            return autostart_command_matches(value)
    except OSError:
        return False


def set_autostart(enabled: bool) -> tuple[bool, str]:
    if os.name != "nt":
        return False, "Автозапуск поддерживается только в Windows"
    try:
        import winreg

        if enabled:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, autostart_command())
            return True, "Автозапуск при входе в Windows включён"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, APP_NAME)
        except FileNotFoundError:
            pass
        return True, "Автозапуск при входе в Windows выключен"
    except OSError as exc:
        return False, f"Не удалось изменить автозапуск: {exc}"


def autostart_status() -> dict:
    return {
        "enabled": is_autostart_enabled(),
        "command": autostart_command(),
        "supported": os.name == "nt",
    }
