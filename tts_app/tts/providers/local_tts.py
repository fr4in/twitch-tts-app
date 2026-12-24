"""Локальный TTS-сервер с OpenAI-совместимым /v1/audio/speech (экспериментально).

Провайдер ничего не запускает сам: пользователь отдельно поднимает сервер
(например, VoxCPM2 или ZONOS3-Mini) и указывает его адрес. Поддерживаются
только loopback по http:// (или https://) и внешние адреса по https://;
редиректы запрещены, ответ ограничен по размеру до и после декодирования.
"""

from __future__ import annotations

import io
import re
import threading
from typing import Any, Iterator
from urllib.parse import urlsplit, urlunsplit

from ...chat_filters import strip_unicode_emojis
from ..audio_utils import OUTPUT_RATE, float_to_pcm16_mono
from .base import (
    CloudProvider,
    CloudVoice,
    HttpResult,
    ProviderError,
    http_error_words,
)

SPEAK_TIMEOUT = 30.0
HEALTH_TIMEOUT = 6.0
MAX_DECODED_PCM_BYTES = 10 * 1024 * 1024  # ~3,5 минуты PCM 24 кГц моно 16 бит
MAX_FIELD_LENGTH = 200
MAX_URL_LENGTH = 500
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def normalize_base_url(value: str) -> str:
    """Проверить и нормализовать адрес сервера (без хвостового / и /v1)."""
    text = str(value or "").strip()
    if not text:
        raise ValueError("не задан адрес сервера")
    if len(text) > MAX_URL_LENGTH:
        raise ValueError(f"адрес сервера длиннее {MAX_URL_LENGTH} символов")
    if any(ch.isspace() or ord(ch) < 32 for ch in text) or "\\" in text:
        raise ValueError("адрес сервера содержит недопустимые символы")
    try:
        parts = urlsplit(text)
        _ = parts.port
    except ValueError:
        raise ValueError("некорректный адрес сервера или порт") from None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("адрес сервера должен начинаться с http:// или https://")
    if parts.username is not None or parts.password is not None:
        raise ValueError("адрес сервера не должен содержать логин или пароль")
    if parts.query or parts.fragment:
        raise ValueError("адрес сервера не должен содержать параметры (?...) или якорь (#...)")
    host = (parts.hostname or "").strip().lower()
    if not host:
        raise ValueError("не указан хост сервера")
    if scheme == "http" and host not in _LOOPBACK_HOSTS:
        raise ValueError(
            "внешний адрес сервера — только https://; http:// разрешён только для localhost или 127.0.0.1"
        )
    path = parts.path.rstrip("/")
    for suffix in ("/v1/audio/speech", "/v1"):
        if path.lower().endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break
    netloc = parts.netloc
    return urlunsplit((scheme, netloc, path, "", ""))


class LocalTtsProvider(CloudProvider):
    provider_id = "local_tts"
    display_name = "Локальный TTS-сервер"
    requires_key = False
    key_optional = True
    needs_base_url = True
    model_editable = True
    voice_editable = True
    experimental = True
    supports_refresh = False
    default_model = ""
    models: list[dict[str, str]] = []
    hint = (
        "Экспериментально: отдельно запущенный сервер с OpenAI-совместимым "
        "POST /v1/audio/speech. Локально — http://127.0.0.1 или http://localhost, "
        "внешний адрес — только https://. Ключ необязателен; при недоступности "
        "сервера сработает резервный локальный голос."
    )

    @property
    def base_url(self) -> str:
        return str(self.settings.base_url or "").strip()

    @property
    def voice(self) -> str:
        return str(self.settings.voice or "").strip()

    def credentials_problem(self) -> str | None:
        if not self.base_url:
            return "не задан адрес сервера"
        try:
            normalize_base_url(self.base_url)
        except ValueError as exc:
            return str(exc)
        if not self.model:
            return "не задана модель"
        if not self.voice:
            return "не задан голос"
        if len(self.model) > MAX_FIELD_LENGTH:
            return f"модель — не длиннее {MAX_FIELD_LENGTH} символов"
        if len(self.voice) > MAX_FIELD_LENGTH:
            return f"голос — не длиннее {MAX_FIELD_LENGTH} символов"
        return None

    def validate_patch(self, patch: dict[str, Any]) -> None:
        super().validate_patch(patch)
        url = patch.get("base_url")
        if url is not None and str(url).strip():
            normalize_base_url(str(url))
        for key in ("model", "voice"):
            value = patch.get(key)
            if value is not None and len(str(value).strip()) > MAX_FIELD_LENGTH:
                raise ValueError(f"{key} — не длиннее {MAX_FIELD_LENGTH} символов")

    def catalog_voices(self) -> list[CloudVoice]:
        if not self.voice:
            return []
        model_label = self.model or "модель не задана"
        return [
            CloudVoice(
                self.voice,
                self.voice,
                f"Локальный TTS-сервер · {model_label} · экспериментально",
            )
        ]

    # ------------------------------------------------------------------ ошибки/здоровье

    def _reason(self, result: HttpResult, prefix: str = "Локальный TTS-сервер ответил") -> str:
        if result.error:
            return self._scrub(result.error)
        status = result.status
        words = self._scrub(http_error_words(result))
        suffix = f": {words}" if words else ""
        if status == 401:
            return "Локальный TTS-сервер не принял ключ (401) — проверьте API-ключ"
        if status == 403:
            return f"Локальный TTS-сервер запретил доступ (403){suffix}"
        if status == 404:
            return f"Локальный TTS-сервер: эндпоинт не найден (404) — проверьте адрес{suffix}"
        if status == 429:
            return "Локальный TTS-сервер: слишком много запросов (429) — попробуйте позже"
        if status in (400, 422):
            return (
                "Локальный TTS-сервер: неверный запрос "
                f"({status}) — проверьте модель и голос{suffix}"
            )
        return f"{prefix} {status}{suffix}"

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _probe_health(self) -> dict[str, Any]:
        base = normalize_base_url(self.base_url)
        result = self._request(
            "GET",
            f"{base}/v1/models",
            headers=self._headers(),
            timeout=HEALTH_TIMEOUT,
        )
        if result.status == 200:
            return {"ok": True, "message": f"Сервер отвечает · модель {self.model}"}
        return {"ok": False, "message": self._reason(result)}

    # ------------------------------------------------------------------ синтез

    def _decode_audio(self, content: bytes) -> bytes:
        try:
            import soundfile as sf
        except ImportError as exc:  # pragma: no cover - soundfile есть в requirements
            raise ProviderError(
                "не установлен soundfile — выполните pip install -r requirements.txt"
            ) from exc
        try:
            info = sf.info(io.BytesIO(content))
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(
                f"не удалось распознать аудио: {self._scrub(str(exc))[:120]}"
            ) from None
        if info.frames <= 0 or info.channels <= 0 or info.samplerate <= 0:
            raise ProviderError("сервер вернул пустое или повреждённое аудио")
        estimated = int(info.frames) * max(1, int(info.channels)) * 2
        if estimated > MAX_DECODED_PCM_BYTES:
            raise ProviderError(
                "декодированное аудио слишком большое "
                f"(> {MAX_DECODED_PCM_BYTES / (1024 * 1024):g} МБ)"
            )
        try:
            samples, sample_rate = sf.read(io.BytesIO(content), dtype="float32", always_2d=True)
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(
                f"не удалось декодировать аудио: {self._scrub(str(exc))[:120]}"
            ) from None
        if samples.size == 0:
            raise ProviderError("сервер вернул пустое или повреждённое аудио")
        if samples.shape[1] > 1:
            mono = samples.mean(axis=1)
        else:
            mono = samples[:, 0]
        pcm = float_to_pcm16_mono(mono, int(sample_rate), OUTPUT_RATE)
        if len(pcm) > MAX_DECODED_PCM_BYTES:
            raise ProviderError(
                "декодированное аудио слишком большое "
                f"(> {MAX_DECODED_PCM_BYTES / (1024 * 1024):g} МБ)"
            )
        return pcm

    def synthesize(
        self,
        text: str,
        voice_id: str,
        stop_event: threading.Event,
    ) -> Iterator[bytes]:
        problem = self.credentials_problem()
        if problem:
            raise ProviderError(f"{self.display_name}: {problem}")
        voice = self.find_voice(voice_id)
        if voice is None:
            raise self.note_failure(f"{self.display_name}: нет такого голоса: {voice_id}")
        base = normalize_base_url(self.base_url)
        speech_text = re.sub(r"\s+", " ", strip_unicode_emojis(text)).strip()
        if not speech_text:
            return
        body = {
            "model": self.model,
            "input": speech_text,
            "voice": voice.voice_id,
            "response_format": "wav",
        }
        result = self._request(
            "POST",
            f"{base}/v1/audio/speech",
            headers={**self._headers(), "Content-Type": "application/json"},
            json_body=body,
            timeout=SPEAK_TIMEOUT,
        )
        if stop_event.is_set():
            return
        if result.error:
            raise self.note_failure(self._reason(result))
        if result.status != 200:
            raise self.note_failure(self._reason(result))
        if not result.content:
            raise self.note_failure(f"{self.display_name} вернул пустой звук")
        try:
            pcm = self._decode_audio(result.content)
            pcm = self.finish_pcm(pcm, self.display_name)
        except ProviderError as exc:
            raise self.note_failure(str(exc)) from None
        self.record_success()
        yield pcm
