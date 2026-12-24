"""Облачный синтез ElevenLabs (REST API v1, вывод pcm_24000)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote

import httpx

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

DEFAULT_URL = "https://api.elevenlabs.io"
DEFAULT_MODEL = "eleven_v4"
SPEAK_TIMEOUT = 20.0
HEALTH_TIMEOUT = 5.0
REFRESH_TIMEOUT = 20.0
REFRESH_TOTAL_TIMEOUT = 30.0
REFRESH_MAX_PAGES = 20
REFRESH_PAGE_SIZE = 100

MODELS: list[dict[str, str]] = [
    {"id": "eleven_v4", "label": "eleven_v4", "note": "новейшая модель: лучшее качество и эмоции"},
    {"id": "eleven_multilingual_v2", "label": "eleven_multilingual_v2", "note": "стабильная мультиязычная модель"},
    {"id": "eleven_flash_v2_5", "label": "eleven_flash_v2_5", "note": "низкая задержка, дешевле"},
    {"id": "eleven_v3", "label": "eleven_v3", "note": "выразительная предыдущая модель"},
]

# Премейд-голоса, которые есть на бесплатном плане (проверены по skill ElevenLabs, декабрь 2026).
DEFAULT_VOICES: list[CloudVoice] = [
    CloudVoice("JBFqnCBsd6RMkjVDRZzb", "George", "ElevenLabs · мужской, повествовательный · облако"),
    CloudVoice("EXAVITQu4vr4xnSDxMaL", "Sarah", "ElevenLabs · женский, мягкий · облако"),
    CloudVoice("onwK4e9ZLuTAKqWW03F9", "Daniel", "ElevenLabs · мужской, уверенный · облако"),
]


class ElevenLabsProvider(CloudProvider):
    provider_id = "elevenlabs"
    display_name = "ElevenLabs"
    requires_key = True
    character_billed = True
    supports_refresh = True
    default_model = DEFAULT_MODEL
    models = MODELS
    hint = (
        "Бесплатный тариф — 10 тыс. кредитов в месяц; коммерческое использование ограничено условиями сервиса. "
        "ElevenLabs ограничивает доступ из России и Беларуси: без VPN сервис может не отвечать. "
        "Голоса — из вашего аккаунта ElevenLabs; кнопка «Обновить голоса» подтягивает актуальный список."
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
        self._cached = self._load_cache()

    def _load_cache(self) -> list[CloudVoice]:
        raw = load_voice_cache(self.data_dir).get(self.provider_id)
        items = raw.get("voices") if isinstance(raw, dict) else raw
        voices: list[CloudVoice] = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            voice_id = str(item.get("voice_id") or "").strip()
            name = str(item.get("name") or voice_id).strip()
            if not voice_id:
                continue
            voices.append(
                CloudVoice(
                    voice_id,
                    name,
                    str(item.get("description") or f"ElevenLabs · {name} · облако"),
                )
            )
        return voices

    def catalog_voices(self) -> list[CloudVoice]:
        return list(self._cached or DEFAULT_VOICES)

    # ------------------------------------------------------------------ ошибки

    def _words(self, result: HttpResult) -> str:
        data = result.json
        text = ""
        if isinstance(data, dict):
            detail = data.get("detail")
            if isinstance(detail, dict):
                text = str(detail.get("message") or detail.get("status") or "")
            elif isinstance(detail, str):
                text = detail
            if not text:
                text = str(data.get("message") or "")
        if not text:
            text = http_error_words(result)
        return self._scrub(text)[:200]

    def _reason(self, result: HttpResult, prefix: str = "ElevenLabs ответил") -> str:
        if result.error:
            return self._scrub(result.error)
        status = result.status
        if status == 401:
            return "ElevenLabs не принял ключ (401) — проверьте API-ключ"
        if status == 402:
            return "ElevenLabs: тариф не позволяет этот голос или модель (402) — проверьте план и голос"
        if status == 403:
            words = self._words(result)
            suffix = f": {words}" if words else ""
            return (
                "ElevenLabs: доступ запрещён (403) — проверьте права API-ключа "
                "и региональные ограничения"
                + suffix
            )
        if status == 422:
            words = self._words(result)
            return "ElevenLabs: неверный голос или модель (422)" + (f": {words}" if words else "")
        if status == 429:
            return "ElevenLabs: превышен лимит запросов (429) — попробуйте позже"
        words = self._words(result)
        return f"{prefix} {status}" + (f": {words}" if words else "")

    def _probe_health(self) -> dict[str, Any]:
        result = self._request(
            "GET",
            f"{self.base_url}/v2/voices",
            params={"page_size": 1},
            headers={"xi-api-key": self.api_key},
            timeout=HEALTH_TIMEOUT,
        )
        if result.status != 200:
            return {"ok": False, "message": self._reason(result)}
        return {
            "ok": True,
            "message": f"Ключ принят · модель {self.model} · голосов в списке: {len(self.catalog_voices())}",
        }

    def refresh_voices(self) -> dict[str, Any]:
        problem = self.credentials_problem()
        if problem:
            raise ProviderError(f"ElevenLabs: {problem}")
        collected: list[CloudVoice] = []
        seen: set[str] = set()
        token: str | None = None
        headers = {"xi-api-key": self.api_key}
        deadline = time.monotonic() + REFRESH_TOTAL_TIMEOUT
        for _page in range(REFRESH_MAX_PAGES):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderError(
                    f"ElevenLabs: обновление списка голосов заняло больше "
                    f"{REFRESH_TOTAL_TIMEOUT:g} с — список не обновлён"
                )
            params: dict[str, Any] = {"page_size": REFRESH_PAGE_SIZE}
            if token:
                params["next_page_token"] = token
            result = self._request(
                "GET",
                f"{self.base_url}/v2/voices",
                params=params,
                headers=headers,
                timeout=min(REFRESH_TIMEOUT, remaining),
            )
            if result.status != 200 or not isinstance(result.json, dict):
                raise ProviderError(self._reason(result, "список голосов не получен:"))
            items = result.json.get("voices")
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    voice_id = str(item.get("voice_id") or item.get("id") or "").strip()
                    if not voice_id or voice_id in seen:
                        continue
                    seen.add(voice_id)
                    name = str(item.get("name") or voice_id).strip()
                    category = str(item.get("category") or "").strip()
                    note = f"ElevenLabs · {category or 'голос'} · облако"
                    collected.append(CloudVoice(voice_id, name, note))
            if not result.json.get("has_more"):
                break
            token = str(result.json.get("next_page_token") or "") or None
            if not token:
                break
        else:
            raise ProviderError(
                f"ElevenLabs: слишком много страниц голосов (>{REFRESH_MAX_PAGES}) — список не обновлён"
            )
        if not collected:
            raise ProviderError("ElevenLabs вернул пустой список голосов")
        save_voice_cache(
            self.data_dir,
            self.provider_id,
            {
                "voices": [
                    {"voice_id": voice.voice_id, "name": voice.name, "description": voice.description}
                    for voice in collected
                ]
            },
        )
        self._cached = collected
        return {"ok": True, "message": f"Загружено голосов: {len(collected)}"}

    def synthesize(
        self,
        text: str,
        voice_id: str,
        stop_event: threading.Event,
    ) -> Iterator[bytes]:
        problem = self.credentials_problem()
        if problem:
            raise ProviderError(f"ElevenLabs: {problem}")
        if self.find_voice(voice_id) is None:
            raise self.note_failure(
                f"ElevenLabs: голос {voice_id} не найден в списке — обновите голоса в настройках"
            )
        url = f"{self.base_url}/v1/text-to-speech/{quote(voice_id, safe='')}"
        body = {
            "text": text,
            "model_id": self.model,
            "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
        }
        result = self._request(
            "POST",
            url,
            params={"output_format": "pcm_24000"},
            headers={
                "xi-api-key": self.api_key,
                "Content-Type": "application/json",
                "Accept": "audio/pcm",
            },
            json_body=body,
            timeout=SPEAK_TIMEOUT,
        )
        if stop_event.is_set():
            return
        if result.status != 200:
            raise self.note_failure(self._reason(result))
        if len(result.content) > MAX_AUDIO_BYTES:
            raise self.note_failure("ElevenLabs вернул слишком большой ответ (>20 МБ) — запрос отклонён")
        try:
            pcm = self.finish_pcm(result.content, "ElevenLabs")
        except ProviderError as exc:
            raise self.note_failure(str(exc)) from None
        self.record_success()
        yield pcm
