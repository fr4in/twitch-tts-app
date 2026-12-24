"""Бесплатные онлайн-голоса Microsoft Edge Neural через пакет edge-tts.

Ключ не нужен; пакет edge_tts отдаёт MP3, который декодируется soundfile
и пересчитывается в PCM 16 бит моно 24 кГц. Протокол неофициальный и
может ломаться со стороны Microsoft — это запасной вариант, не основной.
"""

from __future__ import annotations

import asyncio
import io
import threading
from pathlib import Path
from typing import Any, Iterator

import httpx

from ..audio_utils import OUTPUT_RATE, float_to_pcm16_mono
from .base import (
    MAX_AUDIO_BYTES,
    CloudProvider,
    CloudVoice,
    ProviderError,
    load_voice_cache,
    save_voice_cache,
)

DEFAULT_LANGUAGE = "ru-RU"
SYNTH_TIMEOUT = 25.0

DEFAULT_VOICE_IDS = (
    "ru-RU-SvetlanaNeural",
    "ru-RU-DmitryNeural",
)


def _voice_display(short_name: str) -> str:
    parts = short_name.split("-")
    middle = "-".join(parts[2:]) if len(parts) >= 3 else short_name
    if middle.endswith("Neural") and len(middle) > len("Neural"):
        middle = middle[: -len("Neural")]
    return middle.capitalize() if middle else short_name


def _voice_description(short_name: str, language: str, gender: str = "") -> str:
    tail = f" · {gender}" if gender else ""
    return f"Edge TTS · {language}{tail} · облако"


def _default_voices() -> list[CloudVoice]:
    return [
        CloudVoice(voice_id, _voice_display(voice_id), _voice_description(voice_id, DEFAULT_LANGUAGE))
        for voice_id in DEFAULT_VOICE_IDS
    ]


class EdgeProvider(CloudProvider):
    provider_id = "edge"
    display_name = "Edge TTS"
    requires_key = False
    supports_refresh = True
    language_editable = True
    default_language = DEFAULT_LANGUAGE
    default_model = ""
    models: list[dict[str, str]] = []
    hint = (
        "Бесплатно, без ключа и регистрации. Онлайн-голоса Microsoft Edge Neural; "
        "протокол неофициальный; нужны пакеты edge-tts и soundfile (есть в requirements.txt)."
    )

    def __init__(
        self,
        data_dir: Path,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(data_dir, transport)
        raw = load_voice_cache(self.data_dir).get(self.provider_id)
        self._cache: dict[str, Any] = raw if isinstance(raw, dict) else {}

    def alias_source(self, voice: CloudVoice) -> str:
        prefix = f"{self.language}-"
        name = voice.voice_id
        if name.startswith(prefix):
            name = name[len(prefix):]
        if name.endswith("Neural"):
            name = name[: -len("Neural")]
        return name

    def catalog_voices(self) -> list[CloudVoice]:
        language = self.language or DEFAULT_LANGUAGE
        cached = self._cache.get("voices") if self._cache.get("language") == language else None
        if isinstance(cached, list) and cached:
            voices: list[CloudVoice] = []
            for item in cached:
                if not isinstance(item, dict):
                    continue
                voice_id = str(item.get("voice_id") or "").strip()
                if not voice_id:
                    continue
                name = str(item.get("name") or _voice_display(voice_id))
                voices.append(
                    CloudVoice(
                        voice_id,
                        name,
                        str(item.get("description") or _voice_description(voice_id, language)),
                    )
                )
            if voices:
                return voices
        if language == DEFAULT_LANGUAGE:
            return _default_voices()
        return []

    # ------------------------------------------------------------------ edge_tts

    @staticmethod
    def _run_async(coro: Any) -> Any:
        return asyncio.run(coro)

    def _ensure_packages(self) -> tuple[Any, Any, Any]:
        try:
            import edge_tts  # type: ignore[import-not-found]
            import numpy as np
            import soundfile as sf
        except ImportError as exc:
            raise ProviderError(
                "Edge TTS: не установлены зависимости edge-tts/soundfile — "
                "выполните pip install -r requirements.txt"
            ) from exc
        return edge_tts, sf, np

    def _fetch_remote_voices(self) -> list[dict[str, Any]]:
        edge_tts, _sf, _np = self._ensure_packages()

        async def collect() -> list[dict[str, Any]]:
            return await asyncio.wait_for(edge_tts.list_voices(), timeout=12.0)

        try:
            data = self._run_async(collect())
        except asyncio.TimeoutError:
            raise ProviderError("Edge TTS не ответил вовремя") from None
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"Edge TTS недоступен: {str(exc)[:200]}") from None
        return data if isinstance(data, list) else []

    def _probe_health(self) -> dict[str, Any]:
        items = self._fetch_remote_voices()
        language = self.language or DEFAULT_LANGUAGE
        count = sum(1 for item in items if isinstance(item, dict) and item.get("Locale") == language)
        return {
            "ok": True,
            "message": f"Сервис отвечает · голосов ({language}): {count}",
        }

    def refresh_voices(self) -> dict[str, Any]:
        language = self.language or DEFAULT_LANGUAGE
        items = self._fetch_remote_voices()
        voices: list[CloudVoice] = []
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, dict) or item.get("Locale") != language:
                continue
            short_name = str(item.get("ShortName") or "").strip()
            if not short_name or short_name in seen:
                continue
            seen.add(short_name)
            gender = str(item.get("Gender") or "").strip()
            voices.append(
                CloudVoice(
                    short_name,
                    _voice_display(short_name),
                    _voice_description(short_name, language, gender),
                )
            )
        if not voices:
            raise ProviderError(f"Edge TTS не вернул голосов для языка {language}")
        voices.sort(key=lambda v: v.name.lower())
        self._cache = {
            "language": language,
            "voices": [
                {"voice_id": v.voice_id, "name": v.name, "description": v.description}
                for v in voices
            ],
        }
        save_voice_cache(self.data_dir, self.provider_id, self._cache)
        return {"ok": True, "message": f"Загружено голосов ({language}): {len(voices)}"}

    def synthesize(
        self,
        text: str,
        voice_id: str,
        stop_event: threading.Event,
    ) -> Iterator[bytes]:
        voice = self.find_voice(voice_id)
        if voice is None:
            raise self.note_failure(f"Edge TTS: нет такого голоса: {voice_id}")
        edge_tts, sf, np = self._ensure_packages()

        class _TooLarge(Exception):
            pass

        class _Stopped(Exception):
            pass

        async def _synth() -> bytes:
            communicate = edge_tts.Communicate(text, voice.voice_id)

            async def collect() -> bytes:
                chunks: list[bytes] = []
                total = 0
                stream = communicate.stream()
                try:
                    async for chunk in stream:
                        if stop_event.is_set():
                            raise _Stopped()
                        if chunk.get("type") == "audio" and chunk.get("data"):
                            data = chunk["data"]
                            total += len(data)
                            if total > MAX_AUDIO_BYTES:
                                raise _TooLarge()
                            chunks.append(data)
                finally:
                    aclose = getattr(stream, "aclose", None)
                    if aclose is not None:
                        await aclose()
                return b"".join(chunks)

            return await asyncio.wait_for(collect(), timeout=SYNTH_TIMEOUT)

        try:
            mp3 = self._run_async(_synth())
        except _Stopped:
            return
        except _TooLarge:
            raise self.note_failure(
                "Edge TTS вернул слишком большой ответ (>20 МБ) — запрос отклонён"
            ) from None
        except ProviderError:
            raise
        except asyncio.TimeoutError:
            raise self.note_failure("Edge TTS не ответил вовремя") from None
        except Exception as exc:  # noqa: BLE001
            raise self.note_failure(f"Edge TTS недоступен: {str(exc)[:200]}") from None
        if stop_event.is_set():
            return
        if not mp3:
            raise self.note_failure("Edge TTS вернул пустой звук")
        try:
            samples, sample_rate = sf.read(io.BytesIO(mp3), dtype="float32")
        except Exception as exc:  # noqa: BLE001
            raise self.note_failure(f"Edge TTS: не удалось декодировать MP3: {str(exc)[:160]}") from None
        array = np.asarray(samples, dtype=np.float32)
        if array.ndim > 1:
            array = array.mean(axis=1)
        pcm = float_to_pcm16_mono(array, int(sample_rate), OUTPUT_RATE)
        try:
            pcm = self.finish_pcm(pcm, "Edge TTS")
        except ProviderError as exc:
            raise self.note_failure(str(exc)) from None
        self.record_success()
        yield pcm
