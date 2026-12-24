"""Настройки облачных TTS-сервисов (ключи, модели, fallback).

Хранятся отдельно от config.json, в data/cloud_tts.json: ключи не должны
попадать в ответ /api/config и в сохраняемый панелью черновик настроек.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ... import paths
from ...file_recovery import backup_broken_file
from ...secrets import decrypt_secret, encrypt_secret, is_encrypted

log = logging.getLogger("tts_app")

PROVIDER_IDS = ("fish", "elevenlabs", "openai", "google", "azure", "edge", "yandex", "local_tts")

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
    except FileNotFoundError:
        return copy.deepcopy(default)
    except (OSError, ValueError) as exc:
        log.warning("[файлы] не удалось прочитать %s: %s", path.name, exc.__class__.__name__)
        return copy.deepcopy(default)


class ProviderSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    api_key: str = ""
    model: str = ""
    region: str = ""
    language: str = ""
    folder_id: str = ""
    base_url: str = ""
    voice: str = ""
    monthly_char_limit: int = 0

    @field_validator("monthly_char_limit")
    @classmethod
    def _clean_monthly_char_limit(cls, value: Any) -> int:
        if value is None:
            return 0
        if isinstance(value, bool):
            raise ValueError("лимит символов должен быть целым числом")
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise ValueError("лимит символов должен быть целым числом") from None
        if number < 0:
            raise ValueError("лимит символов не может быть отрицательным")
        return number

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

    @field_validator("base_url")
    @classmethod
    def _clean_base_url(cls, value: str) -> str:
        return str(value or "").strip()

    @field_validator("voice")
    @classmethod
    def _clean_voice(cls, value: str) -> str:
        return str(value or "").strip()


class CloudTtsSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: int = 1
    fallback_to_local: bool = True
    fallback_voice: str = ""
    audio_cache_enabled: bool = False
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

    @staticmethod
    def _repair_settings(raw: dict[str, Any]) -> CloudTtsSettings:
        providers: dict[str, ProviderSettings] = {}
        raw_providers = raw.get("providers") if isinstance(raw.get("providers"), dict) else {}
        for provider_id in PROVIDER_IDS:
            item = raw_providers.get(provider_id)
            if isinstance(item, dict):
                try:
                    providers[provider_id] = ProviderSettings.model_validate(item)
                    continue
                except ValidationError as exc:
                    log.warning(
                        "[облачные TTS] настройки %s повреждены (%s) — сброшены только они",
                        provider_id,
                        exc.error_count(),
                    )
            elif item is not None:
                log.warning("[облачные TTS] настройки %s имеют неверный формат — сброшены", provider_id)
            providers[provider_id] = ProviderSettings()
        fallback_to_local = raw.get("fallback_to_local")
        if not isinstance(fallback_to_local, bool):
            fallback_to_local = True
        fallback_voice = raw.get("fallback_voice")
        audio_cache_enabled = raw.get("audio_cache_enabled")
        if not isinstance(audio_cache_enabled, bool):
            audio_cache_enabled = False
        return CloudTtsSettings(
            fallback_to_local=fallback_to_local,
            fallback_voice=str(fallback_voice or "").strip().lower(),
            audio_cache_enabled=audio_cache_enabled,
            providers=providers,
        )

    def _load(self) -> CloudTtsSettings:
        if not self.path.exists():
            return CloudTtsSettings()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            backup = backup_broken_file(self.path)
            log.warning(
                "[облачные TTS] файл %s не читается (%s)%s — настройки сброшены",
                self.path.name,
                exc.__class__.__name__,
                f", копия: {backup.name}" if backup else "",
            )
            return CloudTtsSettings()
        if not isinstance(raw, dict):
            backup = backup_broken_file(self.path)
            log.warning(
                "[облачные TTS] файл %s имеет неверный формат%s — настройки сброшены",
                self.path.name,
                f", копия: {backup.name}" if backup else "",
            )
            return CloudTtsSettings()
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
        except ValidationError as exc:
            repaired = self._repair_settings(raw)
            backup = backup_broken_file(self.path)
            log.warning(
                "[облачные TTS] файл %s содержит некорректные поля (%s)%s — повреждённые значения сброшены",
                self.path.name,
                exc.error_count(),
                f", копия: {backup.name}" if backup else "",
            )
            try:
                atomic_write_json(self.path, self._encrypted_payload(repaired))
            except OSError as write_exc:
                log.warning(
                    "[облачные TTS] не удалось сохранить исправленный %s: %s",
                    self.path.name,
                    write_exc,
                )
            return repaired
        if needs_migration:
            try:
                atomic_write_json(self.path, self._encrypted_payload(clean))
            except OSError as exc:
                log.warning(
                    "[облачные TTS] не удалось перешифровать %s: %s", self.path.name, exc
                )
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

    def update_cache(self, patch: dict[str, Any]) -> CloudTtsSettings:
        with self._lock:
            data = self._settings.model_dump(mode="json")
            if "enabled" in (patch or {}) and patch["enabled"] is not None:
                data["audio_cache_enabled"] = bool(patch["enabled"])
            return self._save(CloudTtsSettings.model_validate(data))
