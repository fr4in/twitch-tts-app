"""Глобальные хоткеи Windows через Win32 RegisterHotKey (без сторонних библиотек)."""

from __future__ import annotations

import ctypes
import logging
import os
import threading
from typing import Callable

log = logging.getLogger("tts_app")

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

_MODIFIERS = {
    "alt": MOD_ALT,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "super": MOD_WIN,
}

_KEYS = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pgup": 0x21,
    "pageup": 0x21,
    "pgdn": 0x22,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "plus": 0xBB,
    "minus": 0xBD,
    "comma": 0xBC,
    "period": 0xBE,
}
for _i in range(1, 25):
    _KEYS[f"f{_i}"] = 0x70 + (_i - 1)
for _i in range(0, 10):
    _KEYS[f"kp_{_i}"] = 0x60 + _i
    _KEYS[f"num{_i}"] = 0x60 + _i
for _c in "abcdefghijklmnopqrstuvwxyz":
    _KEYS[_c] = ord(_c.upper())
for _d in "0123456789":
    _KEYS[_d] = ord(_d)


def parse_hotkey(value: str) -> tuple[int, int] | None:
    """'ctrl+alt+k' / 'kp_5' / 'ctrl++' → (modifiers, virtual_key) или None."""
    text = str(value or "").strip().lower()
    if not text:
        return None
    if text == "+":
        tokens = ["plus"]
    elif text.endswith("++"):
        head = text[:-2]
        tokens = [part.strip() for part in head.split("+") if part.strip()]
        tokens.append("plus")
    else:
        tokens = [part.strip() for part in text.split("+") if part.strip()]
    if not tokens:
        return None
    key = tokens[-1]
    vk = _KEYS.get(key)
    if vk is None:
        return None
    mods = MOD_NOREPEAT
    for part in tokens[:-1]:
        flag = _MODIFIERS.get(part)
        if flag is None:
            return None
        mods |= flag
    return mods, vk


_SAFE_BARE_VKS = (
    {_KEYS[f"f{index}"] for index in range(1, 25)}
    | {_KEYS[f"kp_{index}"] for index in range(10)}
    | {_KEYS[f"num{index}"] for index in range(10)}
)


def is_safe_hotkey(parsed: tuple[int, int] | None) -> bool:
    """Без модификатора допустимы только F1–F24 и NumPad-клавиши."""
    if parsed is None:
        return False
    mods, vk = parsed
    if mods & (MOD_ALT | MOD_CONTROL | MOD_SHIFT | MOD_WIN):
        return True
    return vk in _SAFE_BARE_VKS


def hotkey_binding_error(value: str) -> str | None:
    """Проверка нового значения хоткея для сохранения из UI/API."""
    text = str(value or "").strip()
    if not text:
        return None
    parsed = parse_hotkey(text)
    if parsed is None:
        return f"не понимаю комбинацию «{text}»"
    if not is_safe_hotkey(parsed):
        return (
            f"одиночная клавиша «{text}» без модификатора запрещена: "
            "используйте Ctrl/Alt/Shift/Win, F1–F24 или NumPad"
        )
    return None


def parse_hotkey_bindings(
    bindings: dict[str, str],
) -> tuple[list[tuple[str, str, int, int]], list[str]]:
    """Разобрать start/stop/skip; небезопасные одиночные клавиши пропустить с предупреждением."""
    parsed: list[tuple[str, str, int, int]] = []
    errors: list[str] = []
    for action in ("start", "stop", "skip"):
        text = str(bindings.get(action) or "").strip()
        if not text:
            continue
        parsed_key = parse_hotkey(text)
        if parsed_key is None:
            errors.append(f"не понимаю комбинацию «{text}» ({action})")
            continue
        if not is_safe_hotkey(parsed_key):
            errors.append(
                f"одиночная клавиша «{text}» ({action}) без модификатора не поддерживается — пропущено"
            )
            continue
        parsed.append((action, text, parsed_key[0], parsed_key[1]))
    return parsed, errors


class HotkeyManager:
    """Регистрирует start/stop/skip и раздаёт WM_HOTKEY в отдельном потоке."""

    def __init__(self, actions: dict[str, Callable[[], None]]):
        self.actions = actions
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._result: dict = {"registered": [], "errors": []}

    def apply(self, enabled: bool, bindings: dict[str, str]) -> dict:
        self.stop()
        if os.name != "nt":
            self._result = {"registered": [], "errors": ["Хоткеи поддерживаются только в Windows"]}
            return dict(self._result)
        if not enabled:
            self._result = {"registered": [], "errors": []}
            return dict(self._result)
        parsed, bind_errors = parse_hotkey_bindings(bindings)
        errors: list[str] = list(bind_errors)
        self._ready.clear()
        self._result = {"registered": [], "errors": list(errors)}
        if not parsed:
            self._result = {"registered": [], "errors": errors}
            return dict(self._result)
        self._thread = threading.Thread(
            target=self._run, args=(parsed, errors), name="hotkeys", daemon=True
        )
        self._thread.start()
        self._ready.wait(timeout=2.0)
        return dict(self._result)

    def _run(self, parsed: list[tuple[str, str, int, int]], initial_errors: list[str]) -> None:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = int(kernel32.GetCurrentThreadId())
        registered: list[tuple[int, str, str]] = []
        errors = list(initial_errors)
        try:
            # Очередь сообщений потока должна существовать до _ready.set(),
            # иначе stop() может потерять WM_QUIT и оставить поток живым.
            msg = wintypes.MSG()
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
            for action, text, mods, vk in parsed:
                hotkey_id = len(registered) + 1
                if user32.RegisterHotKey(None, hotkey_id, mods, vk):
                    registered.append((hotkey_id, action, text))
                else:
                    errors.append(f"не удалось занять «{text}» ({action}) — возможно, занято другой программой")
            self._result = {
                "registered": [{"action": action, "hotkey": text} for _, action, text in registered],
                "errors": errors,
            }
            self._ready.set()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    hotkey_id = int(msg.wParam)
                    for registered_id, action, _ in registered:
                        if registered_id == hotkey_id:
                            callback = self.actions.get(action)
                            if callback is not None:
                                try:
                                    callback()
                                except Exception as exc:  # noqa: BLE001
                                    log.warning("[хоткеи] ошибка действия %s: %s", action, exc)
                            break
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
            self._result = {"registered": self._result.get("registered", []), "errors": errors}
            self._ready.set()
        finally:
            for hotkey_id, _, _ in registered:
                try:
                    user32.UnregisterHotKey(None, hotkey_id)
                except Exception:
                    pass

    def stop(self) -> None:
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            # Дождаться, пока поток создаст очередь сообщений и опубликует thread_id.
            self._ready.wait(timeout=1.0)
            try:
                if self._thread_id:
                    posted = ctypes.windll.user32.PostThreadMessageW(
                        self._thread_id, WM_QUIT, 0, 0
                    )
                    if not posted:
                        log.warning("[хоткеи] не удалось отправить WM_QUIT потоку хоткеев")
            except Exception:
                pass
            thread.join(timeout=1.0)
        self._thread_id = None
