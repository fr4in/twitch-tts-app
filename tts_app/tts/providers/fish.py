"""Облачный синтез Fish Audio (перенос логики fishClient.js из Twitch AI Moderator).

POST /v1/tts с format=pcm и sample_rate=24000 отдаёт PCM 16 бит моно.
Голос — reference_id модели Fish; библиотека голосов хранится в
data/fish_voices.json. Клонирование клипов из панели не поддерживается:
только id из каталога и свои модели аккаунта (GET /model?self=true).
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
from pathlib import Path
from typing import Any, Iterator

import httpx

from ..audio_utils import OUTPUT_RATE
from ..fish_auto import (
    DEFAULT_AUTO_PROFILE,
    MIN_CALIBRATION_LETTERS,
    calibrate_from_pcm,
    count_letters,
    process_pcm,
)
from .base import (
    MAX_AUDIO_BYTES,
    CloudProvider,
    CloudVoice,
    HttpResult,
    ProviderError,
    http_error_words,
    pcm_duration_text,
    slugify,
)
from .store import atomic_write_json, read_json_file

DEFAULT_URL = "https://api.fish.audio"
DEFAULT_MODEL = "s3-pro-free"
# Таймауты потока: заголовки, первый звук, пауза между чанками и общий потолок.
# Общий потолок не даёт зависшему запросу надолго занять единственный поток генерации.
SPEAK_HEADER_TIMEOUT = 10.0
SPEAK_FIRST_CHUNK_TIMEOUT = 10.0
STALL_TIMEOUT = 5.0
SPEAK_TOTAL_TIMEOUT = 25.0
EVENT_POLL_INTERVAL = 0.1
HEALTH_TIMEOUT = 5.0
MODELS_TIMEOUT = 10.0
CALIBRATION_PHRASES = (
    "Съешь же ещё этих мягких французских булок, да выпей чаю.",
)
log = logging.getLogger("tts_app")

FISH_MODELS: list[dict[str, str]] = [
    {"id": "s3-pro-free", "label": "s3-pro-free", "note": "бесплатно по fair use; лимит не опубликован"},
    {"id": "s3-pro", "label": "s3-pro", "note": "платно: $15 за 1 млн байт UTF-8"},
    {"id": "drama-3", "label": "drama-3", "note": "платно: $50 за 1 млн байт UTF-8; выразительная речь"},
]

DEFAULT_SETTINGS: dict[str, Any] = {"speed": 1.0, "volume": 0.0, "latency": "normal"}
LATENCIES = ("normal", "balanced", "low")
LIMITS: dict[str, tuple[float, float]] = {"speed": (0.5, 2.0), "volume": (-20.0, 20.0)}

ID_RE = re.compile(r"^[0-9a-f]{24,32}$", re.IGNORECASE)


class FishProvider(CloudProvider):
    provider_id = "fish"
    display_name = "Fish Audio"
    requires_key = True
    character_billed = True
    supports_refresh = True
    default_model = DEFAULT_MODEL
    models = FISH_MODELS
    hint = (
        "Облачный синтез Fish Audio. Есть бесплатная модель s3-pro-free (fair use). "
        "Голоса добавляются по id из каталога Fish или импортом своих моделей аккаунта."
    )

    def __init__(
        self,
        data_dir: Path,
        transport: httpx.BaseTransport | None = None,
        *,
        header_timeout: float = SPEAK_HEADER_TIMEOUT,
        first_chunk_timeout: float = SPEAK_FIRST_CHUNK_TIMEOUT,
        stall_timeout: float = STALL_TIMEOUT,
        total_timeout: float = SPEAK_TOTAL_TIMEOUT,
        base_url: str = DEFAULT_URL,
    ) -> None:
        super().__init__(data_dir, transport)
        self.header_timeout = max(0.01, float(header_timeout))
        self.first_chunk_timeout = max(0.01, float(first_chunk_timeout))
        self.stall_timeout = max(0.01, float(stall_timeout))
        self.total_timeout = max(0.01, float(total_timeout))
        self.base_url = base_url.rstrip("/")
        self._library_path = self.data_dir / "fish_voices.json"
        self._library = self._load_library()

    # ------------------------------------------------------------------ библиотека

    def _load_library(self) -> list[dict[str, Any]]:
        raw = read_json_file(self._library_path, {"voices": []})
        items = raw.get("voices") if isinstance(raw, dict) else []
        out: list[dict[str, Any]] = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            voice_id = str(item.get("id") or "").strip().lower()
            name = str(item.get("name") or "").strip()
            alias = str(item.get("alias") or "").strip().lower()
            if not (voice_id and name and alias):
                continue
            auto_profile = item.get("auto_profile")
            manual_settings = bool(item.get("manual_settings"))
            settings = self._clean_settings(item.get("settings") or {}, strict=False)
            # Профили старой версии калибровки (без числа букв) могли считать темп
            # по короткой реплике — сбрасываем их авто-скорость/громкость.
            if (
                isinstance(auto_profile, dict)
                and not manual_settings
                and "letters" not in (auto_profile.get("metrics") or {})
            ):
                auto_profile = None
                settings = dict(DEFAULT_SETTINGS)
            out.append(
                {
                    "alias": alias,
                    "name": name,
                    "id": voice_id,
                    "own": bool(item.get("own")),
                    "added": item.get("added") or int(time.time()),
                    "settings": settings,
                    "manual_settings": manual_settings,
                    "auto_profile": auto_profile if isinstance(auto_profile, dict) else None,
                    "unavailable": bool(item.get("unavailable")),
                    "unavailable_reason": str(item.get("unavailable_reason") or ""),
                    "unavailable_at": item.get("unavailable_at"),
                }
            )
        return out

    def _save_library(self) -> None:
        atomic_write_json(
            self._library_path,
            {"version": 1, "voices": self._library},
        )

    def _clean_settings(self, raw: Any, *, strict: bool) -> dict[str, Any]:
        result = dict(DEFAULT_SETTINGS)
        if not isinstance(raw, dict):
            return result
        for key, (low, high) in LIMITS.items():
            if key not in raw or raw[key] is None:
                continue
            try:
                number = float(raw[key])
            except (TypeError, ValueError):
                if strict:
                    raise ValueError(f"{key}: нужно число") from None
                continue
            if number != number:  # NaN
                if strict:
                    raise ValueError(f"{key}: нужно число")
                continue
            if strict and not (low <= number <= high):
                if key == "speed":
                    raise ValueError("скорость Fish Audio — от 0.5 до 2.0")
                raise ValueError("громкость Fish Audio — от -20 до 20 дБ")
            number = min(high, max(low, number))
            result[key] = round(number, 2)
        if raw.get("latency") is not None:
            latency = str(raw.get("latency")).strip().lower()
            if latency in LATENCIES:
                result["latency"] = latency
            elif strict:
                raise ValueError("задержка Fish Audio — normal, balanced или low")
        return result

    def _new_alias(self, name: str) -> str:
        base = f"fish_{slugify(name)}"
        used = {entry["alias"] for entry in self._library}
        alias = base
        suffix = 2
        while alias in used:
            alias = f"{base}_{suffix}"
            suffix += 1
        return alias

    def _find_entry_by_alias(self, alias: str) -> dict[str, Any] | None:
        wanted = str(alias or "").strip().lower()
        for entry in self._library:
            if entry["alias"] == wanted:
                return entry
        return None

    def _find_entry_by_id(self, voice_id: str) -> dict[str, Any] | None:
        wanted = str(voice_id or "").strip().lower()
        for entry in self._library:
            if entry["id"] == wanted:
                return entry
        return None

    def cache_params(self, voice_id: str) -> dict[str, Any]:
        entry = self._find_entry_by_id(voice_id)
        if entry is None:
            return {}
        settings = dict(entry.get("settings") or DEFAULT_SETTINGS)
        return {
            "speed": float(settings.get("speed", 1.0)),
            "volume": float(settings.get("volume", 0.0)),
            "latency": str(settings.get("latency", "normal")),
        }

    @staticmethod
    def _public_auto(profile: Any) -> dict[str, Any] | None:
        if not isinstance(profile, dict):
            return None
        return {
            "version": profile.get("version", 1),
            "cleanup": dict(profile.get("cleanup") or {}),
            "recommended": dict(profile.get("recommended") or {}),
            "metrics": dict(profile.get("metrics") or {}),
            "calibrated_at": profile.get("calibrated_at"),
        }

    def _public_entry(self, entry: dict[str, Any]) -> dict[str, Any]:
        return {
            "alias": entry["alias"],
            "name": entry["name"],
            "voice_id": entry["id"],
            "own": bool(entry["own"]),
            "added": entry["added"],
            "settings": dict(entry["settings"]),
            "manual_settings": bool(entry.get("manual_settings")),
            "auto": self._public_auto(entry.get("auto_profile")),
            "unavailable": bool(entry.get("unavailable")),
            "unavailable_reason": str(entry.get("unavailable_reason") or ""),
            "unavailable_at": entry.get("unavailable_at"),
        }

    def add_voice(self, name: str, voice_id: str) -> dict[str, Any]:
        clean_name = " ".join(str(name or "").split()).strip()
        clean_id = str(voice_id or "").strip().lower()
        if not clean_name:
            raise ValueError("голосу нужно имя")
        if len(clean_name) > 60:
            raise ValueError("имя голоса — не длиннее 60 символов")
        if not ID_RE.match(clean_id):
            raise ValueError("id голоса Fish Audio — 24–32 шестнадцатеричных знака")
        if self._find_entry_by_id(clean_id):
            raise ValueError("голос с таким id уже добавлен")
        entry = {
            "alias": self._new_alias(clean_name),
            "name": clean_name,
            "id": clean_id,
            "own": False,
            "added": int(time.time()),
            "settings": dict(DEFAULT_SETTINGS),
            "manual_settings": False,
            "auto_profile": None,
            "unavailable": False,
            "unavailable_reason": "",
            "unavailable_at": None,
        }
        self._library.append(entry)
        self._save_library()
        return self._public_entry(entry)

    def remove_voice(self, alias: str) -> dict[str, Any]:
        entry = self._find_entry_by_alias(alias)
        if entry is None:
            raise ValueError("нет такого голоса в библиотеке Fish Audio")
        self._library = [item for item in self._library if item is not entry]
        self._save_library()
        return self._public_entry(entry)

    def update_voice(self, alias: str, patch: dict[str, Any]) -> dict[str, Any]:
        entry = self._find_entry_by_alias(alias)
        if entry is None:
            raise ValueError("нет такого голоса в библиотеке Fish Audio")
        merged = dict(entry["settings"])
        for key in ("speed", "volume", "latency"):
            if key in (patch or {}) and patch[key] is not None:
                merged[key] = patch[key]
                entry["manual_settings"] = True
        entry["settings"] = self._clean_settings(merged, strict=True)
        self._save_library()
        return self._public_entry(entry)

    # ------------------------------------------------------------------ голоса

    def catalog_voices(self) -> list[CloudVoice]:
        description = f"Fish Audio · {self.model} · облако"
        return [
            CloudVoice(entry["id"], entry["name"], description, meta={"alias": entry["alias"]})
            for entry in self._library
        ]

    def catalog_entries(self) -> list[tuple[str, CloudVoice]]:
        description = f"Fish Audio · {self.model} · облако"
        return [
            (
                entry["alias"],
                CloudVoice(entry["id"], entry["name"], description, meta={"alias": entry["alias"]}),
            )
            for entry in self._library
            if not entry.get("unavailable")
        ]

    def describe(self) -> dict[str, Any]:
        data = super().describe()
        data["library"] = [self._public_entry(entry) for entry in self._library]
        return data

    def refresh_voices(self) -> dict[str, Any]:
        problem = self.credentials_problem()
        if problem:
            raise ProviderError(f"Fish Audio: {problem}")
        result = self._request(
            "GET",
            f"{self.base_url}/model",
            params={"self": "true", "page_size": 100},
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=MODELS_TIMEOUT,
        )
        if result.status != 200 or not isinstance(result.json, dict):
            raise ProviderError(self._reason(result, "список моделей не получен:"))
        items = result.json.get("items")
        added = 0
        known_ids = {entry["id"] for entry in self._library}
        if isinstance(items, list):
            for model in items:
                if not isinstance(model, dict) or model.get("type") != "tts":
                    continue
                model_id = str(model.get("_id") or "").strip().lower()
                if not model_id or model_id in known_ids:
                    continue
                title = " ".join(str(model.get("title") or model_id).split()).strip() or model_id
                entry = {
                    "alias": self._new_alias(title),
                    "name": title[:60],
                    "id": model_id,
                    "own": True,
                    "added": model.get("created_at") or int(time.time()),
                    "settings": dict(DEFAULT_SETTINGS),
                    "manual_settings": False,
                    "auto_profile": None,
                    "unavailable": False,
                    "unavailable_reason": "",
                    "unavailable_at": None,
                }
                self._library.append(entry)
                known_ids.add(model_id)
                added += 1
        if added:
            self._save_library()
        return {
            "ok": True,
            "message": f"Импортировано своих моделей: {added}; всего в библиотеке: {len(self._library)}",
        }

    # ------------------------------------------------------------------ ошибки/здоровье

    def _words(self, result: HttpResult) -> str:
        return self._scrub(http_error_words(result))

    def _reason(self, result: HttpResult, prefix: str = "Fish Audio ответил") -> str:
        if result.error:
            return self._scrub(result.error)
        status = result.status
        if status == 401:
            return "Fish Audio не принял ключ (401) — проверьте API-ключ"
        if status == 402:
            return "Fish Audio: кончился кредит (402) — бесплатная модель s3-pro-free или пополнение"
        words = self._words(result)
        if words:
            return f"{prefix} {status}: {words}"
        return f"{prefix} {status}"

    def _mark_unavailable(self, voice_id: str, reason: str) -> None:
        entry = self._find_entry_by_id(voice_id)
        if entry is None:
            return
        changed = not entry.get("unavailable")
        entry["unavailable"] = True
        entry["unavailable_reason"] = self._scrub(reason)[:300]
        if not entry.get("unavailable_at"):
            entry["unavailable_at"] = time.time()
        if changed:
            try:
                self._save_library()
            except Exception:
                pass
            log.warning(
                "[облако] Fish Audio: голос «%s» помечен недоступным — %s",
                entry["name"],
                entry["unavailable_reason"],
            )

    def _is_missing_voice(self, voice_id: str, result: HttpResult) -> bool:
        if not voice_id:
            return False
        words = self._words(result)
        return result.status in (403, 404) or (
            result.status == 400
            and bool(re.search(r"reference|not found|model", words, re.IGNORECASE))
        )

    def _error_for_voice(self, name: str, voice_id: str, result: HttpResult) -> str:
        reason = self._reason(result)
        if not voice_id:
            return f"голос Fish Audio по умолчанию: {reason}"
        title = name or voice_id
        who = f"голос «{title}» ({voice_id})" if title.lower() != voice_id.lower() else f"голос {voice_id}"
        words = self._words(result)
        missing = result.status in (403, 404) or (
            result.status == 400 and bool(re.search(r"reference|not found|model", words, re.IGNORECASE))
        )
        if missing:
            return (
                f"{who}: {reason} — у Fish Audio больше нет модели с этим id "
                "(автор удалил её или закрыл доступ). Замените id голоса или уберите его из списка"
            )
        return f"{who}: {reason}"

    def _probe_health(self) -> dict[str, Any]:
        result = self._request(
            "GET",
            f"{self.base_url}/wallet/self/api-credit",
            params={"check_free_credit": "true"},
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=HEALTH_TIMEOUT,
        )
        if result.status != 200 or not isinstance(result.json, dict):
            return {"ok": False, "message": self._reason(result)}
        data = result.json
        try:
            credit = float(data.get("credit") or 0)
        except (TypeError, ValueError):
            credit = 0.0
        free = data.get("has_free_credit")
        parts = [f"Ключ принят, модель {self.model}", f"баланс: {credit:g}"]
        if free is not None:
            parts.append(f"бесплатный кредит: {'да' if free else 'нет'}")
        return {
            "ok": True,
            "message": " · ".join(parts),
            "credit": credit,
            "has_free_credit": free,
        }

    # ------------------------------------------------------------------ синтез

    def _request_pcm(
        self,
        text: str,
        voice_id: str,
        display_name: str,
        settings: dict[str, Any],
        stop_event: threading.Event,
        *,
        timings: dict[str, float] | None = None,
    ) -> bytes | None:
        """Сырой PCM от Fish (без авто-очистки). None — запрос прерван."""
        body: dict[str, Any] = {
            "text": text,
            "format": "pcm",
            "sample_rate": OUTPUT_RATE,
            "prosody": {"speed": settings["speed"], "volume": settings["volume"]},
            "latency": settings["latency"],
        }
        if voice_id:
            body["reference_id"] = voice_id
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "model": self.model,
        }
        url = f"{self.base_url}/v1/tts"
        header_timeout = httpx.Timeout(
            connect=5.0, read=self.header_timeout, write=5.0, pool=5.0
        )
        deadline = time.monotonic() + self.total_timeout
        started = time.perf_counter()
        chunks: list[bytes] = []
        headers_ms = 0.0
        first_chunk_ms: float | None = None
        stream_ms: float | None = None
        finalize_ms = 0.0
        client: httpx.Client | None = None
        reader_thread: threading.Thread | None = None
        try:
            # Общий keep-alive клиент: без нового DNS/TLS-соединения на каждую фразу.
            client = self._acquire_client()
            with client.stream(
                "POST", url, headers=headers, json=body, timeout=header_timeout
            ) as response:
                headers_ms = (time.perf_counter() - started) * 1000.0
                if response.status_code != 200:
                    data = response.read()
                    result = HttpResult(status=response.status_code, content=data)
                    message = self._error_for_voice(display_name, voice_id, result)
                    missing = self._is_missing_voice(voice_id, result)
                    if missing:
                        self._mark_unavailable(voice_id, message)
                    error = self.note_failure(message, unavailable=missing)
                    error.status = response.status_code
                    retry_after = response.headers.get("Retry-After")
                    if retry_after:
                        error.retry_after = retry_after
                    raise error

                events: "queue.Queue[tuple[str, Any]]" = queue.Queue()

                def _reader() -> None:
                    try:
                        for chunk in response.iter_bytes():
                            if chunk:
                                events.put(("data", chunk))
                        events.put(("end", None))
                    except BaseException as exc:  # noqa: BLE001
                        events.put(("error", exc))

                reader_thread = threading.Thread(
                    target=_reader, name="fish-stream", daemon=True
                )
                reader_thread.start()
                got_any = False
                received_bytes = 0
                wait_until: float | None = None
                while True:
                    if stop_event.is_set():
                        response.close()
                        return None
                    now = time.monotonic()
                    if now >= deadline:
                        response.close()
                        self._reset_client(client)
                        raise self.note_failure(
                            f"Fish Audio превысил общий лимит {self.total_timeout:g} с — "
                            "запрос прерван"
                        )
                    if wait_until is None:
                        wait = self.first_chunk_timeout if not got_any else self.stall_timeout
                        wait_until = now + wait
                    slice_timeout = max(0.0, min(wait_until, deadline) - now)
                    try:
                        kind, payload = events.get(
                            timeout=min(slice_timeout, EVENT_POLL_INTERVAL)
                        )
                    except queue.Empty:
                        now = time.monotonic()
                        if now >= deadline:
                            response.close()
                            self._reset_client(client)
                            raise self.note_failure(
                                f"Fish Audio превысил общий лимит {self.total_timeout:g} с — "
                                "запрос прерван"
                            )
                        if now < wait_until:
                            continue
                        response.close()
                        self._reset_client(client)
                        if got_any:
                            message = (
                                "Fish Audio замолчал после "
                                f"{pcm_duration_text(sum(len(c) for c in chunks))} с — "
                                f"пауза в потоке больше {self.stall_timeout:g} с"
                            )
                        else:
                            message = (
                                f"Fish Audio не начал говорить за {self.first_chunk_timeout:g} с"
                            )
                        raise self.note_failure(message)
                    wait_until = None
                    if kind == "data":
                        if first_chunk_ms is None:
                            first_chunk_ms = (time.perf_counter() - started) * 1000.0
                        received_bytes += len(payload)
                        if received_bytes > MAX_AUDIO_BYTES:
                            response.close()
                            raise self.note_failure(
                                "Fish Audio вернул слишком большой ответ (>20 МБ) — запрос прерван"
                            )
                        chunks.append(payload)
                        got_any = True
                    elif kind == "end":
                        stream_ms = (time.perf_counter() - started) * 1000.0
                        break
                    else:
                        self._reset_client(client)
                        if isinstance(payload, httpx.TimeoutException):
                            raise self.note_failure(
                                "Fish Audio замолчал, не прислав остаток фразы"
                            )
                        raise self.note_failure(
                            f"Fish Audio: поток оборвался: {self._scrub(str(payload))[:160]}"
                        )
        except ProviderError:
            raise
        except httpx.TimeoutException:
            self._reset_client(client)
            raise self.note_failure("Fish Audio не ответил вовремя") from None
        except httpx.TransportError as exc:
            self._reset_client(client)
            raise self.note_failure(f"Fish Audio недоступен: {self._scrub(str(exc))[:160]}") from None
        except httpx.HTTPError as exc:
            raise self.note_failure(f"Fish Audio недоступен: {self._scrub(str(exc))[:160]}") from None
        finally:
            if reader_thread is not None and reader_thread.is_alive():
                reader_thread.join(timeout=0.1)
            if client is not None:
                self._release_client(client)
        if stop_event.is_set():
            return None
        try:
            finalize_started = time.perf_counter()
            finished = self.finish_pcm(b"".join(chunks), "Fish Audio")
            finalize_ms = (time.perf_counter() - finalize_started) * 1000.0
        except ProviderError as exc:
            raise self.note_failure(str(exc)) from None
        if timings is not None:
            end_ms = (
                stream_ms
                if stream_ms is not None
                else (time.perf_counter() - started) * 1000.0
            )
            timings.update(
                {
                    "headers_ms": round(headers_ms, 1),
                    "first_chunk_ms": round(
                        first_chunk_ms if first_chunk_ms is not None else end_ms, 1
                    ),
                    "stream_ms": round(end_ms, 1),
                    "finalize_ms": round(finalize_ms, 1),
                    "request_ms": round(end_ms, 1),
                }
            )
        return finished

    def calibrate_voice(
        self,
        alias: str,
        phrases: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        """Автокалибровка голоса: тестовый синтез → метрики → профиль и настройки."""
        entry = self._find_entry_by_alias(alias)
        if entry is None:
            raise ValueError("нет такого голоса в библиотеке Fish Audio")
        problem = self.credentials_problem()
        if problem:
            raise ProviderError(f"Fish Audio: {problem}")
        texts = [str(item).strip() for item in (phrases or CALIBRATION_PHRASES) if str(item).strip()]
        if not texts:
            raise ValueError("нужна хотя бы одна фраза для калибровки")
        settings = dict(entry["settings"])
        raw_items: list[bytes] = []
        for text in texts:
            raw = self._request_pcm(text, entry["id"], entry["name"], settings, threading.Event())
            if raw is None:
                raise ProviderError("Fish Audio: калибровка прервана")
            raw_items.append(raw)
        profile, recommended = calibrate_from_pcm(
            raw_items,
            texts,
            settings,
            manual_settings=bool(entry.get("manual_settings")),
        )
        entry["auto_profile"] = profile
        if entry.get("unavailable"):
            entry["unavailable"] = False
            entry["unavailable_reason"] = ""
            entry["unavailable_at"] = None
        if not entry.get("manual_settings"):
            merged = dict(entry["settings"])
            merged.update({"speed": recommended["speed"], "volume": recommended["volume"]})
            entry["settings"] = self._clean_settings(merged, strict=False)
        self._save_library()
        log.info(
            "[облако] Fish Audio: автонастройка «%s» — скорость %.2f×, громкость %.1f дБ, de-esser %s",
            entry["name"],
            float(entry["settings"]["speed"]),
            float(entry["settings"]["volume"]),
            str(profile.get("cleanup", {}).get("deess", "mild")),
        )
        return self._public_entry(entry)

    def _apply_auto_profile(self, entry: dict[str, Any], raw: bytes, text: str, settings: dict[str, Any]) -> dict[str, Any]:
        profile = entry.get("auto_profile")
        if isinstance(profile, dict):
            return profile
        if count_letters(text) < MIN_CALIBRATION_LETTERS:
            # Короткая реплика не даёт надёжной оценки темпа/шипящих:
            # используем безопасную чистку по умолчанию, профиль не сохраняем.
            return DEFAULT_AUTO_PROFILE
        profile, recommended = calibrate_from_pcm(
            [raw],
            [text],
            settings,
            manual_settings=bool(entry.get("manual_settings")),
        )
        entry["auto_profile"] = profile
        if not entry.get("manual_settings"):
            merged = dict(entry["settings"])
            merged.update({"speed": recommended["speed"], "volume": recommended["volume"]})
            entry["settings"] = self._clean_settings(merged, strict=False)
        try:
            self._save_library()
        except Exception:
            pass
        log.info(
            "[облако] Fish Audio: автонастройка «%s» — скорость %.2f×, громкость %.1f дБ, de-esser %s",
            entry["name"],
            float(entry["settings"]["speed"]),
            float(entry["settings"]["volume"]),
            str(profile.get("cleanup", {}).get("deess", "mild")),
        )
        return profile

    def synthesize(
        self,
        text: str,
        voice_id: str,
        stop_event: threading.Event,
    ) -> Iterator[bytes]:
        problem = self.credentials_problem()
        if problem:
            raise ProviderError(f"Fish Audio: {problem}")
        entry = self._find_entry_by_id(voice_id)
        settings = dict(entry["settings"]) if entry else dict(DEFAULT_SETTINGS)
        display_name = entry["name"] if entry else (voice_id or "по умолчанию")
        timings: dict[str, float] = {}
        raw = self._request_pcm(
            text, voice_id, display_name, settings, stop_event, timings=timings
        )
        if raw is None:
            return
        cleanup_started = time.perf_counter()
        if entry is not None:
            if entry.get("unavailable"):
                entry["unavailable"] = False
                entry["unavailable_reason"] = ""
                entry["unavailable_at"] = None
                try:
                    self._save_library()
                except Exception:
                    pass
            profile = self._apply_auto_profile(entry, raw, text, settings)
        else:
            profile = DEFAULT_AUTO_PROFILE
        cleaned = process_pcm(raw, profile)
        if not cleaned:
            cleaned = raw
        cleanup_ms = (time.perf_counter() - cleanup_started) * 1000.0
        if timings:
            timings["cleanup_ms"] = round(cleanup_ms, 1)
            total_ms = (
                float(timings.get("request_ms", 0.0))
                + float(timings.get("finalize_ms", 0.0))
                + cleanup_ms
            )
            log.info(
                "[fish] %s: заголовки %d мс · первый чанк %d мс · поток %d мс · "
                "финализация %d мс · чистка %d мс · всего %d мс",
                display_name,
                round(float(timings.get("headers_ms", 0.0))),
                round(float(timings.get("first_chunk_ms", 0.0))),
                round(float(timings.get("stream_ms", 0.0))),
                round(float(timings.get("finalize_ms", 0.0))),
                round(cleanup_ms),
                round(total_ms),
            )
        self.record_success()
        yield cleaned
