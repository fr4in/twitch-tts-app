"""Облачный синтез OpenAI через Chat Completions (gpt-audio-1.5, pcm16).

Старый Speech API (/v1/audio/speech, модели tts-1/gpt-4o-mini-tts) закрывается
6 января 2027 года, поэтому провайдер работает через актуальный
/v1/chat/completions с аудио-выходом: модель читает текст вслух, звук
приходит base64 в choices[0].message.audio.data (PCM16, 24 кГц, моно).
"""

from __future__ import annotations

import base64
import binascii
import threading
from pathlib import Path
from typing import Any, Iterator

import httpx

from .base import MAX_AUDIO_BYTES, CloudProvider, CloudVoice, HttpResult, ProviderError, http_error_words

DEFAULT_URL = "https://api.openai.com"
DEFAULT_MODEL = "gpt-audio-1.5"
SPEAK_TIMEOUT = 30.0
HEALTH_TIMEOUT = 6.0

MODELS: list[dict[str, str]] = [
    {
        "id": "gpt-audio-1.5",
        "label": "gpt-audio-1.5",
        "note": "актуальная аудио-модель OpenAI (Chat Completions, аудио-выход)",
    }
]

VOICE_NAMES = (
    "alloy",
    "ash",
    "ballad",
    "coral",
    "echo",
    "fable",
    "nova",
    "onyx",
    "sage",
    "shimmer",
    "verse",
    "marin",
    "cedar",
)

VOICES: list[CloudVoice] = [
    CloudVoice(name, name, f"OpenAI · {name} · облако") for name in VOICE_NAMES
]

SYSTEM_PROMPT = (
    "You are a precise text-to-speech engine. Read the user's message aloud verbatim, "
    "in its original language and with natural intonation. Do not add, remove, translate, "
    "answer, or comment on anything. Output only the spoken version of the text."
)


class OpenAIProvider(CloudProvider):
    provider_id = "openai"
    display_name = "OpenAI"
    requires_key = True
    supports_refresh = False
    default_model = DEFAULT_MODEL
    models = MODELS
    hint = (
        "Работает через Chat Completions с моделью gpt-audio-1.5: она читает текст вслух, "
        "звук возвращается как PCM 24 кГц. Старый Speech API OpenAI закрывается 6 января 2027."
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

    def catalog_voices(self) -> list[CloudVoice]:
        return list(VOICES)

    def _reason(self, result: HttpResult, prefix: str = "OpenAI ответил") -> str:
        if result.error:
            return self._scrub(result.error)
        status = result.status
        words = self._scrub(http_error_words(result))
        if status == 401:
            return "OpenAI не принял ключ (401) — проверьте API-ключ"
        if status == 429:
            return "OpenAI: превышен лимит запросов или кончился баланс (429)"
        if status in (400, 404) and "model" in words.lower():
            return f"OpenAI: модель недоступна для ключа ({status})" + (f": {words}" if words else "")
        return f"{prefix} {status}" + (f": {words}" if words else "")

    def _probe_health(self) -> dict[str, Any]:
        result = self._request(
            "GET",
            f"{self.base_url}/v1/models/{self.model}",
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=HEALTH_TIMEOUT,
        )
        if result.status == 200:
            return {"ok": True, "message": f"Ключ принят, модель {self.model} доступна"}
        return {"ok": False, "message": self._reason(result)}

    def synthesize(
        self,
        text: str,
        voice_id: str,
        stop_event: threading.Event,
    ) -> Iterator[bytes]:
        problem = self.credentials_problem()
        if problem:
            raise ProviderError(f"OpenAI: {problem}")
        voice = str(voice_id or "").strip().lower()
        if self.find_voice(voice) is None:
            raise self.note_failure(f"OpenAI: нет такого голоса: {voice}")
        body = {
            "model": self.model,
            "modalities": ["text", "audio"],
            "audio": {"voice": voice, "format": "pcm16"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": text},
            ],
        }
        result = self._request(
            "POST",
            f"{self.base_url}/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json_body=body,
            timeout=SPEAK_TIMEOUT,
        )
        if stop_event.is_set():
            return
        if result.status != 200:
            raise self.note_failure(self._reason(result))
        data = result.json
        audio_data = ""
        if isinstance(data, dict):
            choices = data.get("choices")
            if isinstance(choices, list) and choices:
                message = choices[0].get("message") if isinstance(choices[0], dict) else None
                if isinstance(message, dict):
                    audio = message.get("audio")
                    if isinstance(audio, dict):
                        audio_data = str(audio.get("data") or "")
        if not audio_data:
            raise self.note_failure("OpenAI вернул ответ без звука (audio.data)")
        try:
            pcm = base64.b64decode(audio_data, validate=False)
        except (binascii.Error, ValueError):
            raise self.note_failure("OpenAI вернул звук в неверном формате (base64)") from None
        if len(pcm) > MAX_AUDIO_BYTES:
            raise self.note_failure("OpenAI вернул слишком большой ответ (>20 МБ) — запрос отклонён")
        try:
            pcm = self.finish_pcm(pcm, "OpenAI")
        except ProviderError as exc:
            raise self.note_failure(str(exc)) from None
        self.record_success()
        yield pcm
