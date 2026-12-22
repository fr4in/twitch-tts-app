"""Фасад облачных TTS-провайдеров, выделенный из TTSService."""

from __future__ import annotations

from typing import Any, Callable

from .config import ConfigStore
from .tts.providers import CloudTtsStore
from .tts.registry import VoiceRegistry
from .voice_aliases import normalize_voice_alias


class ProviderFacade:
    def __init__(
        self,
        *,
        registry: VoiceRegistry,
        cloud_store: CloudTtsStore,
        store: ConfigStore,
        log: Any,
        publish_status: Callable[[], None],
    ) -> None:
        self.registry = registry
        self.cloud_store = cloud_store
        self.store = store
        self.log = log
        self._publish_status = publish_status

    def _apply_cloud_settings(self) -> None:
        self.registry.configure_cloud(self.cloud_store.get())
        self._publish_status()

    def providers_snapshot(self) -> dict[str, Any]:
        settings = self.cloud_store.get()
        return {
            "providers": [self.registry.provider_describe(pid) for pid in self.registry.provider_ids()],
            "fallback": {
                "to_local": bool(settings.fallback_to_local),
                "voice": settings.fallback_voice,
            },
            "local_voices": self.registry.local_voices(),
        }

    def update_provider(self, provider_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        provider = self.registry.get_provider(provider_id)
        clean_patch = {key: value for key, value in (patch or {}).items() if value is not None}
        provider.validate_patch(clean_patch)
        self.cloud_store.update_provider(provider_id, clean_patch)
        self._apply_cloud_settings()
        changed = ", ".join(sorted(clean_patch.keys())) or "без изменений"
        self.log.info("[облако] %s: настройки сохранены (%s)", provider.display_name, changed)
        return self.registry.provider_describe(provider_id)

    def check_provider(self, provider_id: str) -> dict[str, Any]:
        provider = self.registry.get_provider(provider_id)
        health = provider.check_health(force=True)
        self.log.info(
            "[облако] %s: проверка — %s", provider.display_name, health.get("message") or health.get("ok")
        )
        return self.registry.provider_describe(provider_id)

    def refresh_provider_voices(self, provider_id: str) -> dict[str, Any]:
        provider = self.registry.get_provider(provider_id)
        result = provider.refresh_voices()
        self.registry.refresh_catalog()
        self.log.info("[облако] %s: %s", provider.display_name, result.get("message") or "голоса обновлены")
        self._publish_status()
        data = self.registry.provider_describe(provider_id)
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
            if voice and voice not in set(self.registry.local_available_aliases()):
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
        self._publish_status()
        return self.registry.provider_describe("fish")

    def calibrate_fish_voice(self, alias: str) -> dict[str, Any]:
        provider = self.registry.get_provider("fish")
        provider.calibrate_voice(alias)
        self.registry.refresh_catalog()
        self.log.info("[облако] Fish Audio: голос «%s» перекалиброван", alias)
        self._publish_status()
        return self.registry.provider_describe("fish")

    def remove_fish_voice(self, alias: str) -> dict[str, Any]:
        provider = self.registry.get_provider("fish")
        entry = provider.remove_voice(alias)
        self.registry.refresh_catalog()
        self.log.info("[облако] Fish Audio: убран голос «%s»", entry["name"])
        self._publish_status()
        return self.registry.provider_describe("fish")

    def update_fish_voice(self, alias: str, patch: dict[str, Any]) -> dict[str, Any]:
        provider = self.registry.get_provider("fish")
        entry = provider.update_voice(alias, patch)
        self.registry.refresh_catalog()
        self.log.info("[облако] Fish Audio: настройки голоса «%s» обновлены", entry["name"])
        return self.registry.provider_describe("fish")
