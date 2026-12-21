"""Настройки облачных TTS-сервисов (ключи, модели, fallback).

Хранятся отдельно от config.json, в data/cloud_tts.json: ключи не должны
попадать в ответ /api/config и в сохраняемый панелью черновик настроек.
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ... import paths
from ...secrets import decrypt_secret, encrypt_secret, is_encrypted

PROVIDER_IDS = ("fish", "elevenlabs", "openai", "google", "azure", "edge", "yandex")

_REGION_RE = re.compile(r"^[a-z0-9-]{2,40}$")
_LANGUAGE_RE = re.compile(r"^[a-z]{2,3}-[A-Z]{2}$")
_FOLDER_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _clean_api_key(value: Any) -> str:
    text = str(value or "").strip()
    if text and any(ord(ch) < 33 or ord(ch) > 126 for ch in text):
        raise ValueError("в ключе допустимы только латиница, цифры и знаки без пробелов")
    return text


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Атомарная запись JSON с отступами."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def read_json_file(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return copy.deepcopy(default)


class ProviderSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    api_key: str = ""
    model: str = ""
    region: str = ""
    language: str = ""
    folder_id: str = ""

    @field_validator("api_key")
    @classmethod
    def _clean_key(cls, value: str) -> str:
        return _clean_api_key(value)

    @field_validator("model")
    @classmethod
    def _clean_model(cls, value: str) -> str:
        return str(value or "").strip()

    @field_validator("region")
    @classmethod
    def _clean_region(cls, value: str) -> str:
        text = str(value or "").strip().lower()
        if text and not _REGION_RE.match(text):
            raise ValueError("регион — латиница, цифры и дефис, например eastus")
        return text

    @field_validator("language")
    @classmethod
    def _clean_language(cls, value: str) -> str:
        text = str(value or "").strip()
        if text and not _LANGUAGE_RE.match(text):
            raise ValueError("язык — код вида ru-RU или en-US")
        return text

    @field_validator("folder_id")
    @classmethod
    def _clean_folder(cls, value: str) -> str:
        text = str(value or "").strip()
        if text and not _FOLDER_RE.match(text):
            raise ValueError("folder_id — латиница, цифры, дефис и подчёркивание")
        return text


class CloudTtsSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: int = 1
    fallback_to_local: bool = True
    fallback_voice: str = ""
    providers: dict[str, ProviderSettings] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _fill_providers(self) -> "CloudTtsSettings":
        clean: dict[str, ProviderSettings] = {}
        for provider_id in PROVIDER_IDS:
            value = self.providers.get(provider_id)
            clean[provider_id] = value if isinstance(value, ProviderSettings) else ProviderSettings()
        self.providers = clean
        self.fallback_voice = str(self.fallback_voice or "").strip().lower()
        return self


class CloudTtsStore:
    """Потокобезопасное хранилище настроек облачных TTS."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else paths.DATA_DIR / "cloud_tts.json"
        self._lock = threading.RLock()
        self._settings = self._load()

    @staticmethod
    def _encrypted_payload(clean: CloudTtsSettings) -> dict[str, Any]:
        payload = clean.model_dump(mode="json")
        for item in (payload.get("providers") or {}).values():
            if isinstance(item, dict) and item.get("api_key"):
                item["api_key"] = encrypt_secret(str(item["api_key"]))
        return payload

    def _load(self) -> CloudTtsSettings:
        if not self.path.exists():
            return CloudTtsSettings()
        raw = read_json_file(self.path, {})
        if not isinstance(raw, dict):
            raw = {}
        needs_migration = False
        providers = raw.get("providers")
        if isinstance(providers, dict):
            for item in providers.values():
                if not isinstance(item, dict) or "api_key" not in item:
                    continue
                value = item.get("api_key")
                if isinstance(value, str) and value:
                    if not is_encrypted(value):
                        needs_migration = True
                    item["api_key"] = decrypt_secret(value)
        try:
            clean = CloudTtsSettings.model_validate(raw)
        except ValueError:
            return CloudTtsSettings()
        if needs_migration:
            try:
                atomic_write_json(self.path, self._encrypted_payload(clean))
            except Exception:
                pass
        return clean

    def get(self) -> CloudTtsSettings:
        with self._lock:
            return self._settings.model_copy(deep=True)

    def _save(self, settings: CloudTtsSettings) -> CloudTtsSettings:
        clean = CloudTtsSettings.model_validate(settings.model_dump(mode="json"))
        atomic_write_json(self.path, self._encrypted_payload(clean))
        self._settings = clean
        return clean.model_copy(deep=True)

    def update_provider(self, provider_id: str, patch: dict[str, Any]) -> CloudTtsSettings:
        with self._lock:
            data = self._settings.model_dump(mode="json")
            current = dict(data["providers"].get(provider_id) or {})
            for key, value in (patch or {}).items():
                if value is None:
                    continue
                current[key] = value
            data["providers"][provider_id] = current
            return self._save(CloudTtsSettings.model_validate(data))

    def update_fallback(self, patch: dict[str, Any]) -> CloudTtsSettings:
        with self._lock:
            data = self._settings.model_dump(mode="json")
            for key in ("fallback_to_local", "fallback_voice"):
                if key in (patch or {}) and patch[key] is not None:
                    data[key] = patch[key]
            return self._save(CloudTtsSettings.model_validate(data))
