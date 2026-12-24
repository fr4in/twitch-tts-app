"""Облачный синтез Microsoft Azure AI Speech (REST, SSML, riff-24khz-16bit-mono-pcm)."""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any, Iterator
from xml.sax.saxutils import escape as xml_escape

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

DEFAULT_LANGUAGE = "ru-RU"
SPEAK_TIMEOUT = 15.0
HEALTH_TIMEOUT = 6.0
OUTPUT_FORMAT = "riff-24khz-16bit-mono-pcm"

_INVALID_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_SSML_ENTITIES = {'"': "&quot;", "'": "&apos;"}


def _ssml_escape(value: str) -> str:
    """Убрать невалидные для XML 1.0 управляющие символы и экранировать текст/атрибуты."""
    cleaned = _INVALID_XML_CHARS.sub("", str(value or ""))
    return xml_escape(cleaned, _SSML_ENTITIES)

DEFAULT_VOICE_IDS = (
    "ru-RU-SvetlanaNeural",
    "ru-RU-DmitryNeural",
    "ru-RU-DariyaNeural",
)


def _voice_display(short_name: str) -> str:
    parts = short_name.split("-")
    middle = "-".join(parts[2:]) if len(parts) >= 3 else short_name
    if middle.endswith("Neural") and len(middle) > len("Neural"):
        middle = middle[: -len("Neural")]
    return middle.capitalize() if middle else short_name


def _voice_description(short_name: str, language: str, gender: str = "") -> str:
    tail = f" · {gender}" if gender else ""
    return f"Azure Speech · {language}{tail} · облако"


def _default_voices() -> list[CloudVoice]:
    return [
        CloudVoice(
            voice_id,
            _voice_display(voice_id),
            _voice_description(voice_id, DEFAULT_LANGUAGE),
        )
        for voice_id in DEFAULT_VOICE_IDS
    ]


class AzureProvider(CloudProvider):
    provider_id = "azure"
    display_name = "Azure Speech"
    requires_key = True
    character_billed = True
    needs_region = True
    supports_refresh = True
    language_editable = True
    default_language = DEFAULT_LANGUAGE
    default_model = ""
    models: list[dict[str, str]] = []
    hint = (
        "Microsoft Azure AI Speech: нужны ключ и регион ресурса (например, eastus или westeurope). "
        "Голоса зависят от языка; «Обновить голоса» загружает список нейронных голосов выбранного языка."
    )

    def __init__(
        self,
        data_dir: Path,
        transport: httpx.BaseTransport | None = None,
        *,
        base_url: str = "",
    ) -> None:
        super().__init__(data_dir, transport)
        self._url_override = base_url.rstrip("/")
        raw = load_voice_cache(self.data_dir).get(self.provider_id)
        self._cache: dict[str, Any] = raw if isinstance(raw, dict) else {}

    @property
    def base_url(self) -> str:
        if self._url_override:
            return self._url_override
        region = str(self.settings.region or "").strip().lower()
        return f"https://{region}.tts.speech.microsoft.com" if region else ""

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

    # ------------------------------------------------------------------ ошибки

    def _words(self, result: HttpResult) -> str:
        return self._scrub(http_error_words(result))

    def _reason(self, result: HttpResult, prefix: str = "Azure Speech ответил") -> str:
        if result.error:
            return self._scrub(result.error)
        status = result.status
        words = self._words(result)
        suffix = f": {words}" if words else ""
        if status == 400:
            return f"Azure Speech: неверный запрос (400) — проверьте регион и голос{suffix}"
        if status == 401:
            return "Azure Speech не принял ключ (401) — проверьте API-ключ"
        if status == 403:
            return "Azure Speech: доступ запрещён (403) — проверьте API-ключ и регион" + suffix
        if status == 429:
            return "Azure Speech: превышен лимит запросов (429) — попробуйте позже"
        return f"{prefix} {status}{suffix}"

    def _list_headers(self) -> dict[str, str]:
        return {"Ocp-Apim-Subscription-Key": self.api_key}

    def _fetch_voice_list(self, timeout: float) -> HttpResult:
        base = self.base_url
        if not base:
            return HttpResult(error="Azure Speech: не задан регион")
        return self._request(
            "GET",
            f"{base}/cognitiveservices/voices/list",
            headers=self._list_headers(),
            timeout=timeout,
        )

    def _probe_health(self) -> dict[str, Any]:
        result = self._fetch_voice_list(HEALTH_TIMEOUT)
        if result.status != 200:
            return {"ok": False, "message": self._reason(result)}
        items = result.json
        count = len(items) if isinstance(items, list) else 0
        return {
            "ok": True,
            "message": f"Ключ и регион приняты · голосов в сервисе: {count}",
        }

    def refresh_voices(self) -> dict[str, Any]:
        problem = self.credentials_problem()
        if problem:
            raise ProviderError(f"Azure Speech: {problem}")
        language = self.language or DEFAULT_LANGUAGE
        result = self._fetch_voice_list(10.0)
        if result.status != 200 or not isinstance(result.json, list):
            raise ProviderError(self._reason(result, "список голосов не получен:"))
        voices: list[CloudVoice] = []
        seen: set[str] = set()
        for item in result.json:
            if not isinstance(item, dict):
                continue
            if str(item.get("Locale") or "") != language:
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
            raise ProviderError(f"Azure Speech не вернул голосов для языка {language}")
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
        problem = self.credentials_problem()
        if problem:
            raise self.note_failure(f"Azure Speech: {problem}")
        voice = self.find_voice(voice_id)
        if voice is None:
            raise self.note_failure(f"Azure Speech: нет такого голоса: {voice_id}")
        parts = voice.voice_id.split("-")
        language = "-".join(parts[:2]) if len(parts) >= 2 else (self.language or DEFAULT_LANGUAGE)
        ssml = (
            f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
            f'xml:lang="{_ssml_escape(language)}">'
            f'<voice name="{_ssml_escape(voice.voice_id)}">{_ssml_escape(text)}</voice></speak>'
        )
        base = self.base_url
        if not base:
            raise self.note_failure("Azure Speech: не задан регион")
        result = self._request(
            "POST",
            f"{base}/cognitiveservices/v1",
            headers={
                "Ocp-Apim-Subscription-Key": self.api_key,
                "Content-Type": "application/ssml+xml",
                "X-Microsoft-OutputFormat": OUTPUT_FORMAT,
                "User-Agent": "TwitchTTS",
            },
            content=ssml.encode("utf-8"),
            timeout=SPEAK_TIMEOUT,
        )
        if stop_event.is_set():
            return
        if result.status != 200:
            raise self.note_failure(self._reason(result))
        if len(result.content) > MAX_AUDIO_BYTES:
            raise self.note_failure("Azure Speech вернул слишком большой ответ (>20 МБ) — запрос отклонён")
        try:
            pcm = wav_to_pcm16(result.content, OUTPUT_RATE)
        except Exception:  # noqa: BLE001
            raise self.note_failure("Azure Speech вернул звук в неизвестном формате WAV") from None
        try:
            pcm = self.finish_pcm(pcm, "Azure Speech")
        except ProviderError as exc:
            raise self.note_failure(str(exc)) from None
        self.record_success()
        yield pcm
