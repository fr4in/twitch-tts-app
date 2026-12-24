"""Фасад облачных TTS-провайдеров, выделенный из TTSService."""

from __future__ import annotations

from typing import Any, Callable

from .tts.audio_cache import (
    MAX_BYTES,
    MAX_ENTRIES,
    MAX_TEXT_CHARS,
    AudioCache,
)
from .tts.providers import CloudTtsStore
from .tts.registry import VoiceRegistry
from .usage import CharUsageStore
from .voice_aliases import normalize_voice_alias


class ProviderFacade:
    def __init__(
        self,
        *,
        registry: VoiceRegistry,
        cloud_store: CloudTtsStore,
        log: Any,
        publish_status: Callable[[], None],
        usage_store: CharUsageStore | None = None,
        audio_cache: AudioCache | None = None,
    ) -> None:
        self.registry = registry
        self.cloud_store = cloud_store
        self.log = log
        self._publish_status = publish_status
        self.usage_store = usage_store
        self.audio_cache = audio_cache

    def _clear_audio_cache(self) -> None:
        if self.audio_cache is not None:
            self.audio_cache.clear()

    def _apply_cloud_settings(self) -> None:
        self.registry.configure_cloud(self.cloud_store.get())
        self._clear_audio_cache()
        self._publish_status()

    def _provider_usage(
        self, provider_id: str, data: dict[str, Any]
    ) -> dict[str, Any] | None:
        if self.usage_store is None or not data.get("character_billed"):
            return None
        return self.usage_store.snapshot(
            provider_id, int(data.get("monthly_char_limit") or 0)
        )

    def _provider_payload(self, provider_id: str) -> dict[str, Any]:
        data = self.registry.provider_describe(provider_id)
        if self.usage_store is not None:
            data["usage"] = self._provider_usage(provider_id, data)
        return data

    def _free_voices(self) -> list[dict[str, str]]:
        voices = [dict(item) for item in self.registry.local_voices()]
        seen = {item["alias"] for item in voices}
        edge = self.registry.providers.get("edge")
        if edge is not None and edge.is_configured():
            for alias, voice in edge.catalog_entries():
                if alias in seen:
                    continue
                seen.add(alias)
                voices.append(
                    {"alias": alias, "label": f"{edge.display_name} · {voice.name}"}
                )
        return voices

    def _cache_info(self) -> dict[str, Any]:
        settings = self.cloud_store.get()
        cache = self.audio_cache
        return {
            "enabled": bool(settings.audio_cache_enabled),
            "max_entries": cache.max_entries if cache is not None else MAX_ENTRIES,
            "max_bytes": cache.max_bytes if cache is not None else MAX_BYTES,
            "max_text_chars": cache.max_text_chars if cache is not None else MAX_TEXT_CHARS,
        }

    def providers_snapshot(self) -> dict[str, Any]:
        settings = self.cloud_store.get()
        providers: list[dict[str, Any]] = []
        for pid in self.registry.provider_ids():
            data = self._provider_payload(pid)
            if self.usage_store is None:
                data.setdefault("usage", None)
            providers.append(data)
        return {
            "providers": providers,
            "fallback": {
                "to_local": bool(settings.fallback_to_local),
                "voice": settings.fallback_voice,
            },
            "local_voices": self.registry.local_voices(),
            "free_voices": self._free_voices(),
            "cache": self._cache_info(),
        }

    def update_provider(self, provider_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        provider = self.registry.get_provider(provider_id)
        clean_patch = {key: value for key, value in (patch or {}).items() if value is not None}
        provider.validate_patch(clean_patch)
        updated = self.cloud_store.update_provider(provider_id, clean_patch)
        if self.usage_store is not None and "monthly_char_limit" in clean_patch:
            limit = int(
                getattr(updated.providers.get(provider_id), "monthly_char_limit", 0) or 0
            )
            self.usage_store.reconcile_limit(provider_id, limit)
        self._apply_cloud_settings()
        changed = ", ".join(sorted(clean_patch.keys())) or "без изменений"
        self.log.info("[облако] %s: настройки сохранены (%s)", provider.display_name, changed)
        return self._provider_payload(provider_id)

    def update_cache(self, patch: dict[str, Any]) -> dict[str, Any]:
        self.cloud_store.update_cache(patch)
        self._apply_cloud_settings()
        info = self._cache_info()
        self.log.info(
            "[облако] кэш коротких фраз: %s",
            "включён" if info["enabled"] else "выключен",
        )
        return info

    def check_provider(self, provider_id: str) -> dict[str, Any]:
        provider = self.registry.get_provider(provider_id)
        health = provider.check_health(force=True)
        self.log.info(
            "[облако] %s: проверка — %s", provider.display_name, health.get("message") or health.get("ok")
        )
        self._publish_status()
        return self._provider_payload(provider_id)

    def refresh_provider_voices(self, provider_id: str) -> dict[str, Any]:
        provider = self.registry.get_provider(provider_id)
        result = provider.refresh_voices()
        self.registry.refresh_catalog()
        self.log.info("[облако] %s: %s", provider.display_name, result.get("message") or "голоса обновлены")
        self._publish_status()
        data = self._provider_payload(provider_id)
        data["message"] = result.get("message") or ""
        return data

    def update_fallback(self, patch: dict[str, Any]) -> dict[str, Any]:
        current = self.cloud_store.get()
        to_local = current.fallback_to_local
        if "to_local" in (patch or {}) and patch["to_local"] is not None:
            to_local = bool(patch["to_local"])
        voice = current.fallback_voice
        if "voice" in (patch or {}) and patch["voice"] is not None:
            voice = normalize_voice_alias(patch["voice"])
            free_aliases = {item["alias"] for item in self._free_voices()}
            if voice and voice not in free_aliases:
                if voice.startswith("edge_"):
                    raise ValueError(f"Голос Edge недоступен: {voice}")
                raise ValueError(f"Локальный голос недоступен: {voice}")
        self.cloud_store.update_fallback({"fallback_to_local": to_local, "fallback_voice": voice})
        self._apply_cloud_settings()
        self.log.info(
            "[облако] резерв: %s%s",
            "включён" if to_local else "выключен",
            f" ({voice})" if voice else "",
        )
        settings = self.cloud_store.get()
        return {"to_local": bool(settings.fallback_to_local), "voice": settings.fallback_voice}

    def add_fish_voice(self, name: str, voice_id: str) -> dict[str, Any]:
        provider = self.registry.get_provider("fish")
        entry = provider.add_voice(name, voice_id)
        self.registry.refresh_catalog()
        self.log.info("[облако] Fish Audio: добавлен голос «%s» (%s)", entry["name"], entry["alias"])
        try:
            # Новый голос сразу получает авто-профиль; если Fish недоступен,
            # остаётся безопасная чистка по умолчанию и калибровка при первом синтезе.
            profile_entry = provider.calibrate_voice(entry["alias"])
            self.log.info(
                "[облако] Fish Audio: автонастройка «%s» — скорость %.2f×, громкость %.1f дБ",
                entry["name"],
                float(profile_entry["settings"]["speed"]),
                float(profile_entry["settings"]["volume"]),
            )
        except Exception as exc:  # noqa: BLE001
            self.log.warning(
                "[облако] Fish Audio: автокалибровка «%s» не удалась: %s",
                entry["name"],
                exc,
            )
        self._clear_audio_cache()
        self._publish_status()
        return self._provider_payload("fish")

    def calibrate_fish_voice(self, alias: str) -> dict[str, Any]:
        provider = self.registry.get_provider("fish")
        provider.calibrate_voice(alias)
        self.registry.refresh_catalog()
        self._clear_audio_cache()
        self.log.info("[облако] Fish Audio: голос «%s» перекалиброван", alias)
        self._publish_status()
        return self._provider_payload("fish")

    def remove_fish_voice(self, alias: str) -> dict[str, Any]:
        provider = self.registry.get_provider("fish")
        entry = provider.remove_voice(alias)
        self.registry.refresh_catalog()
        self._clear_audio_cache()
        self.log.info("[облако] Fish Audio: убран голос «%s»", entry["name"])
        self._publish_status()
        return self._provider_payload("fish")

    def update_fish_voice(self, alias: str, patch: dict[str, Any]) -> dict[str, Any]:
        provider = self.registry.get_provider("fish")
        entry = provider.update_voice(alias, patch)
        self.registry.refresh_catalog()
        self._clear_audio_cache()
        self.log.info("[облако] Fish Audio: настройки голоса «%s» обновлены", entry["name"])
        self._publish_status()
        return self._provider_payload("fish")
