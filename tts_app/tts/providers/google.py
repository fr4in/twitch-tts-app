"""Облачный синтез Google Cloud Text-to-Speech (REST v1, LINEAR16 24 кГц)."""

from __future__ import annotations

import base64
import binascii
import threading
from pathlib import Path
from typing import Any, Iterator

import httpx

from ..audio_utils import OUTPUT_RATE, wav_to_pcm16
from .base import (
    MAX_AUDIO_BYTES,
    CloudProvider,
    CloudVoice,
    HttpResult,
    ProviderError,
    http_error_words,
    load_voice_cache,
    save_voice_cache,
)

DEFAULT_URL = "https://texttospeech.googleapis.com"
DEFAULT_LANGUAGE = "ru-RU"
SPEAK_TIMEOUT = 15.0
HEALTH_TIMEOUT = 5.0

# Встроенные русские голоса (как в googleClient.js из Twitch AI Moderator).
DEFAULT_VOICE_IDS = (
    "ru-RU-Wavenet-A",
    "ru-RU-Wavenet-B",
    "ru-RU-Wavenet-C",
    "ru-RU-Wavenet-D",
    "ru-RU-Standard-A",
    "ru-RU-Standard-B",
    "ru-RU-Standard-C",
    "ru-RU-Standard-D",
)


def _voice_description(voice_id: str, language: str) -> str:
    lower = voice_id.lower()
    kind = "голос"
    if "wavenet" in lower:
        kind = "WaveNet"
    elif "standard" in lower:
        kind = "Standard"
    elif "neural2" in lower:
        kind = "Neural2"
    elif "chirp" in lower:
        kind = "Chirp"
    return f"Google Cloud TTS · {language} · {kind} · облако"


def _default_voices() -> list[CloudVoice]:
    return [
        CloudVoice(voice_id, voice_id, _voice_description(voice_id, DEFAULT_LANGUAGE))
        for voice_id in DEFAULT_VOICE_IDS
    ]


class GoogleProvider(CloudProvider):
    provider_id = "google"
    display_name = "Google Cloud TTS"
    requires_key = True
    character_billed = True
    supports_refresh = True
    language_editable = True
    default_language = DEFAULT_LANGUAGE
    default_model = ""
    models: list[dict[str, str]] = []
    hint = (
        "Google Cloud Text-to-Speech по API-ключу (X-Goog-Api-Key). "
        "Бесплатно в месяц: 4 млн символов Standard и 4 млн WaveNet, 1 млн Chirp 3: HD "
        "(нужен включённый биллинг; сверх лимита — платно). "
        "Список голосов зависит от языка; «Обновить голоса» загружает актуальные голоса выбранного языка."
    )

    def __init__(
        self,
        data_dir: Path,
        transport: httpx.BaseTransport | None = None,
        *,
        base_url: str = DEFAULT_URL,
    ) -> None:
        super().__init__(data_dir, transport)
        self.base_url = base_url.rstrip("/")
        raw = load_voice_cache(self.data_dir).get(self.provider_id)
        self._cache: dict[str, Any] = raw if isinstance(raw, dict) else {}

    def alias_source(self, voice: CloudVoice) -> str:
        prefix = f"{self.language}-"
        name = voice.name or voice.voice_id
        if name.startswith(prefix):
            name = name[len(prefix):]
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
                voices.append(
                    CloudVoice(
                        voice_id,
                        voice_id,
                        str(item.get("description") or _voice_description(voice_id, language)),
                    )
                )
            if voices:
                return voices
        if language == DEFAULT_LANGUAGE:
            return _default_voices()
        return []

    # ------------------------------------------------------------------ ошибки

    def _words(self, result: HttpResult) -> str:
        return self._scrub(http_error_words(result))

    def _reason(self, result: HttpResult, prefix: str = "Google Cloud TTS ответил") -> str:
        if result.error:
            return self._scrub(result.error)
        status = result.status
        words = self._words(result)
        suffix = f": {words}" if words else ""
        if status == 400:
            return f"Google Cloud TTS: неверный запрос (400) — проверьте голос{suffix}"
        if status == 401:
            return "Google Cloud TTS не принял ключ (401) — проверьте API-ключ"
        if status == 403:
            return (
                "Google Cloud TTS: доступ запрещён (403) — проверьте, что для ключа включён "
                "Text-to-Speech API и биллинг проекта"
            )
        if status == 429:
            return "Google Cloud TTS: превышен лимит запросов (429) — попробуйте позже"
        return f"{prefix} {status}{suffix}"

    def _headers(self) -> dict[str, str]:
        return {"X-Goog-Api-Key": self.api_key}

    def _fetch_voices(self, timeout: float) -> HttpResult:
        return self._request(
            "GET",
            f"{self.base_url}/v1/voices",
            params={"languageCode": self.language or DEFAULT_LANGUAGE},
            headers=self._headers(),
            timeout=timeout,
        )

    def _probe_health(self) -> dict[str, Any]:
        result = self._fetch_voices(HEALTH_TIMEOUT)
        if result.status != 200 or not isinstance(result.json, dict):
            return {"ok": False, "message": self._reason(result)}
        voices = result.json.get("voices")
        count = len(voices) if isinstance(voices, list) else 0
        return {
            "ok": True,
            "message": f"Ключ принят · язык {self.language or DEFAULT_LANGUAGE} · голосов: {count}",
        }

    def refresh_voices(self) -> dict[str, Any]:
        problem = self.credentials_problem()
        if problem:
            raise ProviderError(f"Google Cloud TTS: {problem}")
        language = self.language or DEFAULT_LANGUAGE
        result = self._fetch_voices(10.0)
        if result.status != 200 or not isinstance(result.json, dict):
            raise ProviderError(self._reason(result, "список голосов не получен:"))
        items = result.json.get("voices")
        voices: list[CloudVoice] = []
        seen: set[str] = set()
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                if not name or name in seen:
                    continue
                codes = item.get("languageCodes")
                if isinstance(codes, list) and codes and language not in codes:
                    continue
                seen.add(name)
                voices.append(CloudVoice(name, name, _voice_description(name, language)))
        if not voices:
            raise ProviderError(f"Google Cloud TTS не вернул голосов для языка {language}")
        voices.sort(key=lambda v: v.voice_id)
        self._cache = {
            "language": language,
            "voices": [
                {"voice_id": v.voice_id, "description": v.description} for v in voices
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
        problem = self.credentials_problem()
        if problem:
            raise ProviderError(f"Google Cloud TTS: {problem}")
        voice = self.find_voice(voice_id)
        if voice is None:
            raise self.note_failure(f"Google Cloud TTS: нет такого голоса: {voice_id}")
        parts = voice.voice_id.split("-")
        language_code = "-".join(parts[:2]) if len(parts) >= 2 else (self.language or DEFAULT_LANGUAGE)
        body = {
            "input": {"text": text},
            "voice": {"languageCode": language_code, "name": voice.voice_id},
            "audioConfig": {"audioEncoding": "LINEAR16", "sampleRateHertz": OUTPUT_RATE},
        }
        result = self._request(
            "POST",
            f"{self.base_url}/v1/text:synthesize",
            headers={**self._headers(), "Content-Type": "application/json"},
            json_body=body,
            timeout=SPEAK_TIMEOUT,
        )
        if stop_event.is_set():
            return
        if result.status != 200:
            raise self.note_failure(self._reason(result))
        data = result.json
        audio_b64 = data.get("audioContent") if isinstance(data, dict) else None
        if not isinstance(audio_b64, str) or not audio_b64:
            raise self.note_failure("Google Cloud TTS вернул ответ без звука (audioContent)")
        if len(audio_b64) > MAX_AUDIO_BYTES * 2:
            raise self.note_failure("Google Cloud TTS вернул слишком большой ответ (>20 МБ) — запрос отклонён")
        try:
            wav = base64.b64decode(audio_b64, validate=True)
        except (binascii.Error, ValueError):
            raise self.note_failure("Google Cloud TTS вернул звук в неверном формате (base64)") from None
        if len(wav) > MAX_AUDIO_BYTES:
            raise self.note_failure("Google Cloud TTS вернул слишком большой ответ (>20 МБ) — запрос отклонён")
        try:
            pcm = wav_to_pcm16(wav, OUTPUT_RATE)
        except Exception:  # noqa: BLE001
            raise self.note_failure("Google Cloud TTS вернул звук в неизвестном формате WAV") from None
        try:
            pcm = self.finish_pcm(pcm, "Google Cloud TTS")
        except ProviderError as exc:
            raise self.note_failure(str(exc)) from None
        self.record_success()
        yield pcm
