"""Облачный синтез Yandex SpeechKit (API v1, lpcm 48 кГц → PCM 24 кГц)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Iterator

import httpx

from ..audio_utils import OUTPUT_RATE, pcm16_resample
from .base import MAX_AUDIO_BYTES, CloudProvider, CloudVoice, HttpResult, ProviderError, http_error_words

DEFAULT_URL = "https://tts.api.cloud.yandex.net"
SAMPLE_RATE = 48000
SPEAK_TIMEOUT = 15.0
HEALTH_TIMEOUT = 10.0
LANGUAGE = "ru-RU"

VOICE_IDS = (
    "alena",
    "filipp",
    "ermil",
    "jane",
    "omazh",
    "zahar",
    "marina",
    "masha",
    "dasha",
    "julia",
)

VOICES: list[CloudVoice] = [
    CloudVoice(voice_id, voice_id.capitalize(), f"Yandex SpeechKit · {LANGUAGE} · облако")
    for voice_id in VOICE_IDS
]


class YandexProvider(CloudProvider):
    provider_id = "yandex"
    display_name = "Yandex SpeechKit"
    requires_key = True
    character_billed = True
    needs_folder = True
    supports_refresh = False
    default_model = ""
    models: list[dict[str, str]] = []
    hint = (
        "Yandex SpeechKit API v1: нужен API-ключ сервисного аккаунта (заголовок Api-Key). "
        "folder_id необязателен, если ключ уже привязан к каталогу. "
        "«Проверить связь» делает короткий пробный синтез (тратит несколько символов квоты)."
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

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Api-Key {self.api_key}"}

    def _reason(self, result: HttpResult, prefix: str = "Yandex SpeechKit ответил") -> str:
        if result.error:
            return self._scrub(result.error)
        status = result.status
        words = self._scrub(http_error_words(result))
        suffix = f": {words}" if words else ""
        if status == 401:
            return "Yandex SpeechKit не принял ключ (401) — проверьте API-ключ"
        if status == 403:
            return (
                "Yandex SpeechKit: доступ запрещён (403) — проверьте права сервисного аккаунта и folder_id"
                + suffix
            )
        if status == 429:
            return "Yandex SpeechKit: превышен лимит запросов (429) — попробуйте позже"
        if status == 400:
            return f"Yandex SpeechKit: неверный запрос (400) — проверьте голос{suffix}"
        return f"{prefix} {status}{suffix}"

    def _tts_request(self, text: str, voice_id: str, timeout: float) -> HttpResult:
        payload: dict[str, str] = {
            "text": text,
            "lang": LANGUAGE,
            "voice": voice_id,
            "format": "lpcm",
            "sampleRateHertz": str(SAMPLE_RATE),
        }
        if self.settings.folder_id:
            payload["folderId"] = self.settings.folder_id
        return self._request(
            "POST",
            f"{self.base_url}/speech/v1/tts:synthesize",
            headers=self._headers(),
            data=payload,
            timeout=timeout,
        )

    def _probe_health(self) -> dict[str, Any]:
        result = self._tts_request("Проверка связи", "alena", HEALTH_TIMEOUT)
        if result.status != 200:
            return {"ok": False, "message": self._reason(result)}
        if not result.content:
            return {"ok": False, "message": "Yandex SpeechKit вернул пустой ответ"}
        return {"ok": True, "message": "Ключ принят, сервис отвечает (пробный синтез выполнен)"}

    def synthesize(
        self,
        text: str,
        voice_id: str,
        stop_event: threading.Event,
    ) -> Iterator[bytes]:
        problem = self.credentials_problem()
        if problem:
            raise ProviderError(f"Yandex SpeechKit: {problem}")
        voice = self.find_voice(voice_id)
        if voice is None:
            raise self.note_failure(f"Yandex SpeechKit: нет такого голоса: {voice_id}")
        result = self._tts_request(text, voice.voice_id, SPEAK_TIMEOUT)
        if stop_event.is_set():
            return
        if result.status != 200:
            raise self.note_failure(self._reason(result))
        if len(result.content) > MAX_AUDIO_BYTES:
            raise self.note_failure("Yandex SpeechKit вернул слишком большой ответ (>20 МБ) — запрос отклонён")
        try:
            pcm = pcm16_resample(result.content, SAMPLE_RATE, OUTPUT_RATE)
        except ProviderError as exc:
            raise self.note_failure(str(exc)) from None
        except Exception as exc:  # noqa: BLE001
            raise self.note_failure(
                f"Yandex SpeechKit вернул звук в неверном формате LPCM: {self._scrub(str(exc))[:160]}"
            ) from None
        try:
            pcm = self.finish_pcm(pcm, "Yandex SpeechKit")
        except ProviderError as exc:
            raise self.note_failure(str(exc)) from None
        self.record_success()
        yield pcm
