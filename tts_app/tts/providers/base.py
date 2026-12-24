"""Общий контракт и помощники облачных TTS-провайдеров.

Провайдер получает текст и voice_id, отдаёт PCM 16 бит моно 24 кГц —
тот же формат, что и локальные движки. Ключи никогда не попадают в
тексты ошибок, describe() и логи.
"""

from __future__ import annotations

import copy
import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import httpx

from ..audio_utils import OUTPUT_RATE
from .store import ProviderSettings, atomic_write_json, read_json_file

HEALTH_TTL = 60.0
HEALTH_TIMEOUT = 5.0
MAX_AUDIO_BYTES = 20 * 1024 * 1024  # ~11 минут PCM 24 кГц моно; защита от гигантского ответа

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


class ProviderError(RuntimeError):
    """Ошибка облачного синтеза с текстом, который можно показать человеку."""

    status: int | None = None
    retry_after: str | None = None


class VoiceUnavailableError(ProviderError):
    """Голос/модель удалена или недоступна у облачного провайдера."""


def slugify(value: str) -> str:
    """Транслитерация в безопасный для команды чата алиас."""
    out: list[str] = []
    for ch in str(value or "").lower():
        if ch in _TRANSLIT:
            out.append(_TRANSLIT[ch])
        elif ch.isascii() and ch.isalnum():
            out.append(ch)
        else:
            out.append("_")
    slug = re.sub(r"_+", "_", "".join(out)).strip("_")
    return slug[:40] or "voice"


@dataclass
class CloudVoice:
    voice_id: str
    name: str
    description: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class HttpResult:
    status: int = 0
    content: bytes = b""
    error: str | None = None
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", "replace")

    @property
    def json(self) -> Any:
        try:
            return json.loads(self.text) if self.text else None
        except ValueError:
            return None


def http_error_words(result: HttpResult, max_len: int = 200) -> str:
    """Человекочитаемые слова ошибки из JSON-тела (message/detail/error.message)."""
    data = result.json
    words: Any = ""
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            words = error.get("message") or error.get("code") or ""
        if not words:
            detail = data.get("detail")
            if isinstance(detail, dict):
                words = detail.get("message") or detail.get("detail") or ""
            elif isinstance(detail, str):
                words = detail
        if not words:
            words = data.get("message") or ""
    elif isinstance(data, list) and data:
        words = str(data[0])
    return str(words or "").strip()[:max_len]


def load_voice_cache(data_dir: Path) -> dict[str, Any]:
    path = Path(data_dir) / "cloud_voices.json"
    data = read_json_file(path, {})
    return data if isinstance(data, dict) else {}


def save_voice_cache(data_dir: Path, provider_id: str, payload: Any) -> None:
    path = Path(data_dir) / "cloud_voices.json"
    data = load_voice_cache(data_dir)
    data[provider_id] = payload
    atomic_write_json(path, data)


class CloudProvider:
    """Базовый класс облачного TTS-провайдера."""

    provider_id = ""
    display_name = ""
    requires_key = True
    key_optional = False
    needs_region = False
    needs_folder = False
    needs_base_url = False
    model_editable = False
    voice_editable = False
    experimental = False
    character_billed = False
    supports_refresh = False
    language_editable = False
    default_model = ""
    default_language = ""
    models: list[dict[str, str]] = []
    hint = ""

    def __init__(self, data_dir: Path, transport: httpx.BaseTransport | None = None) -> None:
        self.data_dir = Path(data_dir)
        self._transport = transport
        self.settings = ProviderSettings()
        self.stats: dict[str, int] = {"spoken": 0, "failed": 0}
        self.latency_stats: dict[str, float] = {"last_ms": 0.0, "avg_ms": 0.0}
        self._latency_count = 0
        self._latency_total_ms = 0.0
        self.failures: list[dict[str, Any]] = []
        self._health: dict[str, Any] | None = None
        self._health_at = 0.0
        self._lock = threading.RLock()
        self._client_cond = threading.Condition()
        self._http_client: httpx.Client | None = None
        self._client_active = 0
        self._retired_clients: dict[httpx.Client, int] = {}
        self._retired_closing = 0
        self._closing = False

    # ------------------------------------------------------------------ настройки

    def configure(self, settings: ProviderSettings) -> None:
        old = self.settings
        new = settings.model_copy(deep=True)
        self.settings = new
        if (
            old.api_key != new.api_key
            or old.model != new.model
            or old.region != new.region
            or old.language != new.language
            or old.folder_id != new.folder_id
            or old.base_url != new.base_url
            or old.voice != new.voice
            or old.enabled != new.enabled
        ):
            self._health = None
            self._health_at = 0.0

    @property
    def api_key(self) -> str:
        return str(self.settings.api_key or "").strip()

    @property
    def model(self) -> str:
        return str(self.settings.model or self.default_model or "").strip()

    @property
    def language(self) -> str:
        return str(self.settings.language or self.default_language or "").strip()

    def credentials_problem(self) -> str | None:
        if self.requires_key and not self.api_key:
            return "не задан API-ключ"
        if self.needs_region and not self.settings.region:
            return "не задан регион"
        return None

    def config_problem(self) -> str | None:
        if not self.settings.enabled:
            return "выключен"
        return self.credentials_problem()

    def is_configured(self) -> bool:
        return self.config_problem() is None

    def validate_patch(self, patch: dict[str, Any]) -> None:
        model = patch.get("model")
        if model is not None and self.models:
            allowed = {item["id"] for item in self.models}
            if model and model not in allowed:
                raise ValueError(
                    f"нет такой модели {self.display_name}: {model}. "
                    f"Доступны: {', '.join(sorted(allowed))}"
                )

    def _scrub(self, text: str) -> str:
        value = str(text or "")
        # folder_id — не секрет (нужен UI для редактирования), но в текстах ошибок
        # тоже скрываем как идентификатор каталога.
        for secret in (self.api_key, str(self.settings.folder_id or "")):
            if secret:
                value = value.replace(secret, "***")
        return value

    # ------------------------------------------------------------------ HTTP

    def _new_client(self) -> httpx.Client:
        return httpx.Client(
            timeout=httpx.Timeout(connect=5.0, read=HEALTH_TIMEOUT, write=5.0, pool=5.0),
            transport=self._transport,
            follow_redirects=False,
        )

    @staticmethod
    def _timeout_for(timeout: float | httpx.Timeout) -> httpx.Timeout:
        if isinstance(timeout, httpx.Timeout):
            return timeout
        return httpx.Timeout(connect=5.0, read=float(timeout), write=5.0, pool=5.0)

    def _acquire_client(self) -> httpx.Client:
        with self._client_cond:
            while self._closing:
                self._client_cond.wait()
            if self._http_client is None:
                self._http_client = self._new_client()
            self._client_active += 1
            return self._http_client

    def _release_client(self, client: httpx.Client | None = None) -> None:
        to_close: httpx.Client | None = None
        with self._client_cond:
            if client is None:
                client = self._http_client
            if client is not None:
                if client is self._http_client:
                    if self._client_active > 0:
                        self._client_active -= 1
                else:
                    active = self._retired_clients.get(client)
                    if active is not None:
                        if active <= 1:
                            del self._retired_clients[client]
                            to_close = client
                            self._retired_closing += 1
                        else:
                            self._retired_clients[client] = active - 1
            self._client_cond.notify_all()
        if to_close is not None:
            try:
                self._close_client_quietly(to_close)
            finally:
                with self._client_cond:
                    self._retired_closing -= 1
                    self._client_cond.notify_all()

    @staticmethod
    def _close_client_quietly(client: httpx.Client | None) -> None:
        if client is None:
            return
        try:
            client.close()
        except Exception:
            pass

    def _reset_client(self, client: httpx.Client | None) -> None:
        """Отцепить общий клиент после транспортного сбоя.

        Сбрасываем только если переданный client всё ещё текущий: старый
        упавший запрос не должен сбрасывать уже созданный новый клиент.
        Отцепленный клиент закроется после завершения всех своих активных
        запросов.
        """
        if client is None:
            return
        to_close: httpx.Client | None = None
        with self._client_cond:
            if client is not self._http_client:
                return
            self._http_client = None
            active = self._client_active
            self._client_active = 0
            if active > 0:
                self._retired_clients[client] = active
            else:
                to_close = client
                self._retired_closing += 1
            self._client_cond.notify_all()
        if to_close is not None:
            try:
                self._close_client_quietly(to_close)
            finally:
                with self._client_cond:
                    self._retired_closing -= 1
                    self._client_cond.notify_all()

    def close(self) -> None:
        """Закрыть общий HTTP-клиент, дождавшись активных запросов."""
        with self._client_cond:
            while self._closing:
                self._client_cond.wait()
            self._closing = True
            while (
                self._client_active > 0
                or self._retired_clients
                or self._retired_closing > 0
            ):
                self._client_cond.wait()
            client = self._http_client
            self._http_client = None
        try:
            self._close_client_quietly(client)
        finally:
            with self._client_cond:
                self._closing = False
                self._client_cond.notify_all()

    def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        data: Any = None,
        content: bytes | None = None,
        timeout: float = HEALTH_TIMEOUT,
    ) -> HttpResult:
        client: httpx.Client | None = None
        try:
            client = self._acquire_client()
            with client.stream(
                method,
                url,
                headers=headers,
                params=params,
                json=json_body,
                data=data,
                content=content,
                timeout=self._timeout_for(timeout),
            ) as response:
                headers_map = {
                    key.lower(): value for key, value in response.headers.items()
                }
                raw_length = headers_map.get("content-length")
                if raw_length:
                    try:
                        declared = int(raw_length)
                    except ValueError:
                        declared = 0
                    if declared > MAX_AUDIO_BYTES:
                        return HttpResult(
                            status=response.status_code,
                            headers=headers_map,
                            error=f"{self.display_name}: ответ слишком большой",
                        )
                body = bytearray()
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    body.extend(chunk)
                    if len(body) > MAX_AUDIO_BYTES:
                        return HttpResult(
                            status=response.status_code,
                            headers=headers_map,
                            error=f"{self.display_name}: ответ слишком большой",
                        )
                return HttpResult(
                    status=response.status_code,
                    content=bytes(body),
                    headers=headers_map,
                )
        except httpx.TimeoutException:
            self._reset_client(client)
            return HttpResult(error=f"{self.display_name} не ответил вовремя")
        except httpx.TransportError as exc:
            self._reset_client(client)
            return HttpResult(error=f"{self.display_name} недоступен: {self._scrub(str(exc))[:160]}")
        except httpx.HTTPError as exc:
            return HttpResult(error=f"{self.display_name} недоступен: {self._scrub(str(exc))[:160]}")
        except Exception as exc:  # noqa: BLE001
            return HttpResult(error=f"{self.display_name}: запрос не удался: {self._scrub(str(exc))[:160]}")
        finally:
            if client is not None:
                self._release_client(client)

    # ------------------------------------------------------------------ статистика

    def note_failure(self, message: str, *, unavailable: bool = False) -> ProviderError:
        clean = self._scrub(message)
        with self._lock:
            self.stats["failed"] += 1
            self.failures.insert(0, {"at": time.time(), "error": clean})
            del self.failures[12:]
        if unavailable:
            return VoiceUnavailableError(clean)
        return ProviderError(clean)

    def record_success(self) -> None:
        with self._lock:
            self.stats["spoken"] += 1

    def record_timing(self, elapsed_ms: float) -> None:
        """Запомнить длительность успешного синтеза (последнюю и среднюю)."""
        value = max(0.0, float(elapsed_ms))
        with self._lock:
            self._latency_count += 1
            self._latency_total_ms += value
            self.latency_stats["last_ms"] = round(value, 1)
            self.latency_stats["avg_ms"] = round(self._latency_total_ms / self._latency_count, 1)

    # ------------------------------------------------------------------ голоса

    def catalog_voices(self) -> list[CloudVoice]:
        return []

    def alias_source(self, voice: CloudVoice) -> str:
        return voice.name or voice.voice_id

    def catalog_entries(self) -> list[tuple[str, CloudVoice]]:
        voices = sorted(self.catalog_voices(), key=lambda v: (slugify(self.alias_source(v)), v.voice_id))
        entries: list[tuple[str, CloudVoice]] = []
        used: set[str] = set()
        for voice in voices:
            base = f"{self.provider_id}_{slugify(self.alias_source(voice))}"
            alias = base
            suffix = 2
            while alias in used:
                alias = f"{base}_{suffix}"
                suffix += 1
            used.add(alias)
            entries.append((alias, voice))
        return entries

    def find_voice(self, voice_id: str) -> CloudVoice | None:
        wanted = str(voice_id or "").strip().lower()
        for voice in self.catalog_voices():
            if voice.voice_id.lower() == wanted:
                return voice
        return None

    def cache_params(self, voice_id: str) -> dict[str, Any]:
        """Параметры запроса, влияющие на звук и входящие в ключ кэша."""
        return {}

    def refresh_voices(self) -> dict[str, Any]:
        raise ValueError("У этого сервиса встроенный список голосов — обновление не нужно")

    # ------------------------------------------------------------------ здоровье

    def check_health(self, force: bool = False) -> dict[str, Any]:
        with self._lock:
            if not force and self._health is not None and time.time() - self._health_at < HEALTH_TTL:
                return dict(self._health)
        problem = self.credentials_problem()
        if problem:
            result: dict[str, Any] = {"ok": False, "message": f"{self.display_name}: {problem}"}
        else:
            try:
                result = self._probe_health()
            except ProviderError as exc:
                result = {"ok": False, "message": str(exc)}
            except Exception as exc:  # noqa: BLE001
                result = {"ok": False, "message": f"{self.display_name}: {self._scrub(str(exc))[:200]}"}
        with self._lock:
            self._health = result
            self._health_at = time.time()
        return dict(result)

    def _probe_health(self) -> dict[str, Any]:
        return {"ok": True, "message": f"{self.display_name}: ключ задан"}

    # ------------------------------------------------------------------ описание

    def describe(self) -> dict[str, Any]:
        problem = self.config_problem()
        entries = self.catalog_entries()
        with self._lock:
            health = dict(self._health) if self._health else None
            checked_at = self._health_at or None
            stats = dict(self.stats)
            latency = dict(self.latency_stats)
            failures = [dict(item) for item in self.failures[:5]]
        return {
            "id": self.provider_id,
            "name": self.display_name,
            "enabled": bool(self.settings.enabled),
            "configured": problem is None,
            "status": "ready" if problem is None else ("disabled" if not self.settings.enabled else "needs_setup"),
            "status_text": "Готов" if problem is None else str(problem)[0].upper() + str(problem)[1:],
            "has_key": bool(self.api_key),
            "requires_key": self.requires_key,
            "key_optional": self.key_optional,
            "needs_region": self.needs_region,
            "needs_folder": self.needs_folder,
            "needs_base_url": self.needs_base_url,
            "model_editable": self.model_editable,
            "voice_editable": self.voice_editable,
            "experimental": self.experimental,
            "character_billed": bool(self.character_billed),
            "model": self.model,
            "models": [copy.deepcopy(item) for item in self.models],
            "region": self.settings.region,
            "base_url": self.settings.base_url,
            "voice": self.settings.voice,
            "monthly_char_limit": int(self.settings.monthly_char_limit or 0),
            "language": self.language,
            "language_editable": self.language_editable,
            "folder_id": self.settings.folder_id,
            "supports_refresh": self.supports_refresh,
            "hint": self.hint,
            "voices": [
                {
                    "alias": alias,
                    "voice_id": voice.voice_id,
                    "name": voice.name,
                    "description": voice.description,
                }
                for alias, voice in entries
            ],
            "health": health,
            "checked_at": checked_at,
            "stats": stats,
            "latency": latency,
            "failures": failures,
        }

    # ------------------------------------------------------------------ синтез

    def synthesize(
        self,
        text: str,
        voice_id: str,
        stop_event: threading.Event,
    ) -> Iterator[bytes]:
        raise NotImplementedError

    @staticmethod
    def finish_pcm(data: bytes, label: str = "сервис") -> bytes:
        if not data:
            raise ProviderError(f"{label} вернул пустой звук")
        if len(data) % 2:
            data = data[:-1]
        if not data:
            raise ProviderError(f"{label} вернул пустой звук")
        return data


def pcm_duration_text(pcm_len: int, rate: int = OUTPUT_RATE) -> str:
    return f"{pcm_len / 2.0 / float(rate):.1f}".replace(".", ",")
