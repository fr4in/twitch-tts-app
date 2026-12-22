"""Шифрование секретов на диске (Windows DPAPI) и маскирование в логах.

DPAPI привязывает шифрование к текущей учётной записи Windows: скопировать
файл на другой ПК/под другого пользователя можно, но расшифровать — нет.
Секреты хранятся в JSON с префиксом ``dpapi:``; старые значения без префикса
читаются как plaintext и при первой загрузке переписываются зашифрованными.

Вне Windows (разработка и кроссплатформенные тесты) DPAPI недоступен:
``encrypt_secret`` возвращает строку как есть, а ``decrypt_secret`` для
``dpapi:``-строк возвращает пустую строку. Этот контракт закреплён в
``tests/test_security.py``; релизное приложение работает только на Windows.
"""

from __future__ import annotations

import base64
import ctypes
import logging
import os
import re
import secrets as _stdlib_secrets
from ctypes import wintypes
from pathlib import Path

log = logging.getLogger("tts_app")

PREFIX = "dpapi:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1
_ENTROPY = b"TwitchTTS.secrets.v1"


class SecretError(RuntimeError):
    pass


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.c_void_p)]


def _make_blob(data: bytes) -> tuple[_DataBlob, object]:
    buffer = ctypes.create_string_buffer(data, max(1, len(data)))
    blob = _DataBlob(len(data), ctypes.cast(buffer, ctypes.c_void_p))
    return blob, buffer


def _dpapi(protect: bool, data: bytes) -> bytes:
    if os.name != "nt":
        raise OSError("DPAPI доступен только в Windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    blob_type = ctypes.POINTER(_DataBlob)
    if protect:
        fn = crypt32.CryptProtectData
        fn.argtypes = [
            blob_type,
            wintypes.LPCWSTR,
            blob_type,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            blob_type,
        ]
    else:
        fn = crypt32.CryptUnprotectData
        fn.argtypes = [
            blob_type,
            ctypes.c_void_p,
            blob_type,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            blob_type,
        ]
    fn.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_blob, _in_buf = _make_blob(data)
    entropy_blob, _entropy_buf = _make_blob(_ENTROPY)
    out_blob = _DataBlob()
    if protect:
        ok = fn(
            ctypes.byref(in_blob),
            "TwitchTTS",
            ctypes.byref(entropy_blob),
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
    else:
        ok = fn(
            ctypes.byref(in_blob),
            None,
            ctypes.byref(entropy_blob),
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        try:
            kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))
        except Exception:
            pass


def is_encrypted(value: object) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt_secret(value: str) -> str:
    """Зашифровать строку в формат ``dpapi:<base64>`` (идемпотентно)."""
    text = str(value or "")
    if not text or text.startswith(PREFIX):
        return text
    if os.name != "nt":
        # Контракт dev/test вне Windows: plaintext без префикса dpapi:
        # (см. tests/test_security.py).
        return text
    try:
        token = _dpapi(True, text.encode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise SecretError(f"не удалось зашифровать секрет: {exc}") from exc
    return PREFIX + base64.b64encode(token).decode("ascii")


def decrypt_secret(value: str) -> str:
    """Расшифровать ``dpapi:...``; plaintext возвращается как есть.

    Если расшифровать не удалось (файл от другого пользователя/ПК или
    повреждён) — возвращает пустую строку и пишет предупреждение, чтобы
    приложение не падало, а секрет считался незаданным.
    """
    text = str(value or "")
    if not text:
        return ""
    if not text.startswith(PREFIX):
        return text
    if os.name != "nt":
        # Зашифрованные на Windows значения вне Windows расшифровать нельзя.
        return ""
    try:
        raw = base64.b64decode(text[len(PREFIX):].encode("ascii"), validate=True)
        return _dpapi(False, raw).decode("utf-8")
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "[секреты] не удалось расшифровать значение (%s) — считается незаданным",
            exc.__class__.__name__,
        )
        return ""


# --------------------------------------------------------------------------- API token


def load_or_create_api_token(path: Path) -> str:
    """Прочитать локальный API-токен (DPAPI) или сгенерировать новый."""
    file_path = Path(path)
    try:
        raw = file_path.read_text(encoding="utf-8").strip()
        token = decrypt_secret(raw)
        if len(token) >= 24:
            return token
    except OSError:
        pass
    token = _stdlib_secrets.token_urlsafe(32)
    try:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(encrypt_secret(token) + "\n", encoding="utf-8")
    except OSError as exc:
        log.warning("[секреты] не удалось сохранить локальный API-токен: %s", exc)
    return token


def read_api_token(path: Path) -> str:
    """Прочитать существующий API-токен, не создавая новый."""
    try:
        raw = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    token = decrypt_secret(raw)
    return token if len(token) >= 24 else ""


# --------------------------------------------------------------------------- маскирование логов

_MASK_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)(PASS\s+oauth:)([^\s]+)"), r"\1***"),
    (re.compile(r"(?i)(oauth:)([A-Za-z0-9._~+/=-]{8,})"), r"\1***"),
    (re.compile(r"(?i)(Bearer\s+)([A-Za-z0-9._~+/=-]{8,})"), r"\1***"),
    (
        re.compile(
            r"(?i)((?:api[_-]?key|access_token|refresh_token|client_secret|folder_id|token|secret|password)"
            r"\s*[=:]\s*[\"']?)([^\"'\s&,;}]+)"
        ),
        r"\1***",
    ),
    (re.compile(r"dpapi:[A-Za-z0-9+/=]+"), "dpapi:***"),
]


def mask_secrets(text: str) -> str:
    value = str(text or "")
    for pattern, replacement in _MASK_PATTERNS:
        value = pattern.sub(replacement, value)
    return value


class MaskSecretsFilter(logging.Filter):
    """Маскировать секреты в сообщениях логов (защита в глубину)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
            masked = mask_secrets(message)
            if masked != message:
                record.msg = masked
                record.args = ()
        except Exception:
            pass
        return True
