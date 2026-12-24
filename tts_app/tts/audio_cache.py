"""In-memory LRU-кэш коротких фраз облачных TTS-провайдеров.

Хранит сырой PCM до обработки `audio_fx`; выключен по умолчанию и
сбрасывается при выключении или изменении настроек облачных провайдеров.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from typing import Any

MAX_ENTRIES = 128
MAX_BYTES = 20 * 1024 * 1024
MAX_TEXT_CHARS = 160


def _round_param(value: Any) -> Any:
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return round(value, 3)
    if isinstance(value, dict):
        return {str(key): _round_param(item) for key, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_round_param(item) for item in value]
    return str(value)


class AudioCache:
    def __init__(
        self,
        *,
        max_entries: int = MAX_ENTRIES,
        max_bytes: int = MAX_BYTES,
        max_text_chars: int = MAX_TEXT_CHARS,
    ) -> None:
        if max_entries <= 0 or max_bytes <= 0 or max_text_chars <= 0:
            raise ValueError("лимиты кэша должны быть положительными")
        self.max_entries = int(max_entries)
        self.max_bytes = int(max_bytes)
        self.max_text_chars = int(max_text_chars)
        self._entries: OrderedDict[str, bytes] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    @property
    def entries(self) -> int:
        with self._lock:
            return len(self._entries)

    @property
    def total_bytes(self) -> int:
        with self._lock:
            return self._bytes

    def build_key(
        self,
        *,
        provider_id: str,
        model: str,
        voice_id: str,
        text: str,
        params: dict[str, Any] | None = None,
        speed: float | None = None,
    ) -> str | None:
        if not text or len(text) > self.max_text_chars:
            return None
        merged_params = dict(params or {})
        if speed is not None:
            merged_params["speed"] = float(speed)
        normalized = _round_param(merged_params)
        params_json = json.dumps(
            normalized,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        text_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        return f"v1|{provider_id}|{model}|{voice_id}|{params_json}|{text_hash}"

    def get(self, key: str | None) -> bytes | None:
        if not key:
            return None
        with self._lock:
            value = self._entries.get(key)
            if value is None:
                return None
            self._entries.move_to_end(key)
            return value

    def put(self, key: str | None, pcm: bytes) -> None:
        if not key or not pcm:
            return
        data = bytes(pcm)
        if len(data) > self.max_bytes:
            return
        with self._lock:
            old = self._entries.pop(key, None)
            if old is not None:
                self._bytes -= len(old)
            while self._entries and (
                len(self._entries) >= self.max_entries
                or self._bytes + len(data) > self.max_bytes
            ):
                _, evicted = self._entries.popitem(last=False)
                self._bytes -= len(evicted)
            self._entries[key] = data
            self._bytes += len(data)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0
