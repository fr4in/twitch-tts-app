"""Каталог голосов: локальные движки Supertonic 3 / Piper и облачные TTS-провайдеры."""

from __future__ import annotations

import gc
import sys
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator

import httpx

from .. import paths
from ..voice_aliases import PIPER_VOICES, SUPERTONIC_VOICES, normalize_voice_alias
from .audio_utils import OUTPUT_RATE, pcm16_to_wav
from .piper import PiperEngine
from .providers import (
    PROVIDER_IDS,
    CloudProvider,
    CloudTtsSettings,
    ProviderSettings,
    create_providers,
)
from .supertonic import SupertonicEngine

LOCAL_ENGINES = ("supertonic", "piper")


@dataclass
class VoiceInfo:
    alias: str
    engine: str
    voice_id: str
    label: str
    description: str
    available: bool

    def to_dict(self) -> dict:
        return asdict(self)


class VoiceRegistry:
    def __init__(
        self,
        models_dir: Path | None = None,
        *,
        data_dir: Path | None = None,
        transport: httpx.BaseTransport | None = None,
        provider_settings: CloudTtsSettings | None = None,
    ) -> None:
        self.models_dir = Path(models_dir) if models_dir else paths.MODELS_DIR
        self.data_dir = Path(data_dir) if data_dir else paths.DATA_DIR
        self.supertonic = SupertonicEngine(self.models_dir / "supertonic-3")
        self.piper = PiperEngine(self.models_dir / "piper")
        self.providers: dict[str, CloudProvider] = create_providers(self.data_dir, transport)
        self._engines: dict[str, Any] = {
            "supertonic": self.supertonic,
            "piper": self.piper,
            **self.providers,
        }
        self._catalog: dict[str, VoiceInfo] | None = None
        self._lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._last_local_use: float | None = None
        self._local_active = 0
        self._warming = 0
        self._cloud = CloudTtsSettings()
        self.configure_cloud(provider_settings or CloudTtsSettings())

    # ------------------------------------------------------------------ облако

    def configure_cloud(self, settings: CloudTtsSettings) -> None:
        with self._lock:
            self._cloud = settings.model_copy(deep=True)
            for provider_id, provider in self.providers.items():
                provider.configure(self._cloud.providers.get(provider_id) or ProviderSettings())
            self._catalog = None

    def close(self) -> None:
        """Закрыть HTTP-клиенты облачных провайдеров."""
        for provider in self.providers.values():
            try:
                provider.close()
            except Exception:
                pass

    def refresh_catalog(self) -> None:
        with self._lock:
            self._catalog = None

    def provider_ids(self) -> tuple[str, ...]:
        return PROVIDER_IDS

    def get_provider(self, provider_id: str) -> CloudProvider:
        provider = self.providers.get(provider_id)
        if provider is None:
            raise KeyError(provider_id)
        return provider

    def provider_describe(self, provider_id: str) -> dict[str, Any]:
        return self.get_provider(provider_id).describe()

    def is_cloud_engine(self, engine: str) -> bool:
        return engine in self.providers

    def is_cloud_alias(self, alias: str | None) -> bool:
        canonical = normalize_voice_alias(alias)
        if not canonical:
            return False
        info = self.catalog().get(canonical)
        if info is not None:
            return info.engine in self.providers
        return any(canonical.startswith(f"{provider_id}_") for provider_id in self.providers)

    # ------------------------------------------------------------------ каталог

    def build_catalog(self) -> dict[str, VoiceInfo]:
        catalog: dict[str, VoiceInfo] = {}
        supertonic_available = set(self.supertonic.available_voices())
        for voice_id in SUPERTONIC_VOICES:
            alias = voice_id.lower()
            available = voice_id in supertonic_available
            catalog[alias] = VoiceInfo(
                alias=alias,
                engine="supertonic",
                voice_id=voice_id,
                label=f"Supertonic {voice_id}",
                description="Supertonic 3 · локальный ONNX · 24 кГц",
                available=available,
            )
        for voice_id in self.piper.available_voices():
            alias = voice_id
            catalog[alias] = VoiceInfo(
                alias=alias,
                engine="piper",
                voice_id=voice_id,
                label=f"Piper {voice_id.capitalize()}",
                description="Piper · локальный ONNX · 24 кГц",
                available=True,
            )
        for provider_id in PROVIDER_IDS:
            provider = self.providers[provider_id]
            if not provider.is_configured():
                continue
            for alias, voice in provider.catalog_entries():
                if alias in catalog:
                    continue
                catalog[alias] = VoiceInfo(
                    alias=alias,
                    engine=provider_id,
                    voice_id=voice.voice_id,
                    label=f"{provider.display_name} · {voice.name}",
                    description=voice.description or f"{provider.display_name} · облако",
                    available=True,
                )
        return catalog

    def catalog(self, refresh: bool = False) -> dict[str, VoiceInfo]:
        with self._lock:
            if self._catalog is None or refresh:
                self._catalog = self.build_catalog()
            return dict(self._catalog)

    def catalog_list(self) -> list[dict]:
        return [info.to_dict() for info in self.catalog(refresh=True).values()]

    def available_aliases(self) -> list[str]:
        return [alias for alias, info in self.catalog().items() if info.available]

    def local_available_aliases(self) -> list[str]:
        return [
            alias
            for alias, info in self.catalog().items()
            if info.available and info.engine in LOCAL_ENGINES
        ]

    def local_voices(self) -> list[dict[str, str]]:
        catalog = self.catalog()
        return [
            {"alias": alias, "label": catalog[alias].label}
            for alias in self.local_available_aliases()
        ]

    def models_status(self) -> dict[str, Any]:
        """Состояние локальных моделей для подсказки об установке в панели."""
        supertonic_available = set(self.supertonic.available_voices())
        missing_supertonic = [voice for voice in SUPERTONIC_VOICES if voice not in supertonic_available]
        piper_available = set(self.piper.available_voices())
        missing_piper = [voice for voice in PIPER_VOICES if voice not in piper_available]
        script = "install_models.ps1" if getattr(sys, "frozen", False) else r"tools\install_models.ps1"
        return {
            "installed": not missing_supertonic and not missing_piper,
            "command": f"powershell -NoProfile -ExecutionPolicy Bypass -File .\\{script}",
            "missing_supertonic": missing_supertonic,
            "missing_piper": missing_piper,
            "total_supertonic": len(SUPERTONIC_VOICES),
            "total_piper": len(PIPER_VOICES),
            "total_voices": len(SUPERTONIC_VOICES) + len(PIPER_VOICES),
            "sources": [
                {
                    "label": "Supertonic 3",
                    "url": "https://huggingface.co/supertone-oss-archive/supertonic-3",
                    "license": "OpenRAIL-M",
                },
                {
                    "label": "Piper voices",
                    "url": "https://huggingface.co/rhasspy/piper-voices",
                    "license": "см. MODEL_CARD",
                },
            ],
        }

    def choose_fallback_voice(self, preferred: str = "") -> str | None:
        local = self.local_available_aliases()
        if not local:
            return None
        canonical = normalize_voice_alias(preferred)
        if canonical and canonical in local:
            return canonical
        if "f1" in local:
            return "f1"
        return sorted(local)[0]

    def warmup_local_voices(
        self,
        preferred: str = "",
        fallback: str = "",
        *,
        random_choice: bool = False,
    ) -> list[str]:
        """Фоновый прогрев только тех локальных движков, которые могут участвовать в озвучке."""
        preferred_alias = normalize_voice_alias(preferred)
        fallback_alias = normalize_voice_alias(fallback)
        supertonic_aliases = {voice.lower() for voice in SUPERTONIC_VOICES}
        warm_supertonic = (
            preferred_alias in supertonic_aliases
            or fallback_alias in supertonic_aliases
            or (random_choice and bool(self.supertonic.available_voices()))
        )
        piper_aliases = set(self.piper.available_voices())
        piper_targets: list[str] = []
        for candidate in (preferred_alias, fallback_alias):
            if candidate and candidate in piper_aliases and candidate not in piper_targets:
                piper_targets.append(candidate)

        with self._lifecycle_lock:
            self._warming += 1
            self._last_local_use = time.monotonic()
        warmed: list[str] = []
        try:
            if warm_supertonic:
                try:
                    self.supertonic.warmup()
                    warmed.append("supertonic")
                except Exception:  # noqa: BLE001
                    pass
            for alias in piper_targets:
                try:
                    self.piper.warmup(alias)
                    warmed.append(alias)
                except Exception:  # noqa: BLE001
                    pass
        finally:
            with self._lifecycle_lock:
                self._warming -= 1
                self._last_local_use = time.monotonic()
        return warmed

    def _unload_local_engines_locked(self) -> list[str]:
        unloaded: list[str] = []
        if self.supertonic.unload():
            unloaded.append("supertonic")
        if self.piper.unload():
            unloaded.append("piper")
        return unloaded

    def unload_local_voices(self) -> list[str]:
        """Выгрузить локальные модели и кэши голосов из памяти."""
        with self._lifecycle_lock:
            self._last_local_use = None
            unloaded = self._unload_local_engines_locked()
        if unloaded:
            gc.collect()
        return unloaded

    def unload_local_voices_if_idle(self, idle_sec: float) -> list[str]:
        """Выгрузить локальные модели, если ими не пользовались дольше `idle_sec`."""
        if idle_sec <= 0:
            return []
        now = time.monotonic()
        with self._lifecycle_lock:
            if self._warming > 0 or self._local_active > 0:
                return []
            if self._last_local_use is None or now - self._last_local_use < idle_sec:
                return []
            self._last_local_use = None
            unloaded = self._unload_local_engines_locked()
        if unloaded:
            gc.collect()
        return unloaded

    def resolve(self, alias: str | None) -> VoiceInfo | None:
        canonical = normalize_voice_alias(alias)
        if not canonical:
            return None
        info = self.catalog().get(canonical)
        if info and info.available:
            return info
        return None

    def synthesize_chunks(
        self,
        alias: str,
        text: str,
        stop_event: threading.Event | None = None,
    ) -> Iterator[bytes]:
        info = self.resolve(alias)
        if info is None:
            raise ValueError(f"голос недоступен: {alias}")
        stop = stop_event or threading.Event()
        engine = self._engines[info.engine]
        is_local = info.engine in LOCAL_ENGINES
        if is_local:
            with self._lifecycle_lock:
                self._local_active += 1
                self._last_local_use = time.monotonic()
        started = time.perf_counter()
        completed = False
        try:
            yield from engine.synthesize(text, info.voice_id, stop)
            completed = True
        except Exception:
            if isinstance(engine, CloudProvider):
                # Провайдер мог пометить голос недоступным/изменить каталог —
                # сбрасываем кэш, чтобы голос сразу исчез из выбора и рандома.
                self.refresh_catalog()
            raise
        finally:
            if is_local:
                with self._lifecycle_lock:
                    self._local_active = max(0, self._local_active - 1)
                    self._last_local_use = time.monotonic()
            if completed and isinstance(engine, CloudProvider) and not stop.is_set():
                engine.record_timing((time.perf_counter() - started) * 1000.0)

    def synthesize_pcm(
        self,
        alias: str,
        text: str,
        stop_event: threading.Event | None = None,
    ) -> bytes:
        chunks = list(self.synthesize_chunks(alias, text, stop_event))
        return b"".join(chunks)

    def synthesize_wav(
        self,
        alias: str,
        text: str,
        stop_event: threading.Event | None = None,
    ) -> bytes:
        pcm = self.synthesize_pcm(alias, text, stop_event)
        return pcm16_to_wav(pcm, OUTPUT_RATE)
