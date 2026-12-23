"""Облачные TTS-провайдеры."""

from __future__ import annotations

from pathlib import Path

import httpx

from .azure import AzureProvider
from .base import CloudProvider, CloudVoice, ProviderError, VoiceUnavailableError
from .edge import EdgeProvider
from .elevenlabs import ElevenLabsProvider
from .fish import FishProvider
from .google import GoogleProvider
from .local_tts import LocalTtsProvider
from .openai import OpenAIProvider
from .store import PROVIDER_IDS, CloudTtsSettings, CloudTtsStore, ProviderSettings
from .yandex import YandexProvider

PROVIDER_CLASSES: dict[str, type[CloudProvider]] = {
    "fish": FishProvider,
    "elevenlabs": ElevenLabsProvider,
    "openai": OpenAIProvider,
    "google": GoogleProvider,
    "azure": AzureProvider,
    "edge": EdgeProvider,
    "yandex": YandexProvider,
    "local_tts": LocalTtsProvider,
}


def create_providers(
    data_dir: Path, transport: httpx.BaseTransport | None = None
) -> dict[str, CloudProvider]:
    providers: dict[str, CloudProvider] = {}
    for provider_id in PROVIDER_IDS:
        cls = PROVIDER_CLASSES[provider_id]
        providers[provider_id] = cls(data_dir, transport)
    return providers


__all__ = [
    "AzureProvider",
    "CloudProvider",
    "CloudTtsSettings",
    "CloudTtsStore",
    "CloudVoice",
    "EdgeProvider",
    "ElevenLabsProvider",
    "FishProvider",
    "GoogleProvider",
    "LocalTtsProvider",
    "OpenAIProvider",
    "PROVIDER_CLASSES",
    "PROVIDER_IDS",
    "ProviderError",
    "ProviderSettings",
    "VoiceUnavailableError",
    "YandexProvider",
    "create_providers",
]
