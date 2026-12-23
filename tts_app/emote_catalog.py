"""Каталог сторонних смайлов канала: публичные наборы 7TV, BTTV и FFZ.

Список кодов не хранится в репозитории и не настраивается вручную: он
загружается по `broadcaster_user_id` из публичных API и кэшируется в памяти.
Любая ошибка сети игнорируется — остаются только смайлы Twitch.
"""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable
from urllib.parse import quote

import httpx

from . import __version__

EMOTE_TTL_SEC = 6 * 3600.0
EMOTE_RETRY_SEC = 15 * 60.0
EMOTE_TIMEOUT_SEC = 5.0
EMOTE_MAX_BYTES = 2 * 1024 * 1024


def parse_7tv_emotes(payload: Any) -> set[str]:
    if not isinstance(payload, dict):
        return set()
    emote_set = payload.get("emote_set")
    if not isinstance(emote_set, dict):
        return set()
    out: set[str] = set()
    for emote in emote_set.get("emotes") or []:
        if not isinstance(emote, dict):
            continue
        name = str(emote.get("name") or "").strip()
        if name:
            out.add(name)
    return out


def parse_bttv_emotes(payload: Any) -> set[str]:
    if not isinstance(payload, dict):
        return set()
    out: set[str] = set()
    for key in ("channelEmotes", "sharedEmotes"):
        for emote in payload.get(key) or []:
            if not isinstance(emote, dict):
                continue
            code = str(emote.get("code") or emote.get("name") or "").strip()
            if code:
                out.add(code)
    return out


def parse_ffz_emotes(payload: Any) -> set[str]:
    if not isinstance(payload, dict):
        return set()
    sets = payload.get("sets")
    if not isinstance(sets, dict):
        return set()
    out: set[str] = set()
    for emote_set in sets.values():
        if not isinstance(emote_set, dict):
            continue
        for emote in emote_set.get("emoticons") or []:
            if not isinstance(emote, dict):
                continue
            name = str(emote.get("name") or "").strip()
            if name:
                out.add(name)
    return out


def emote_source_urls(broadcaster_id: str) -> tuple[tuple[str, str, Callable[[Any], set[str]]], ...]:
    broadcaster = quote(str(broadcaster_id or "").strip(), safe="")
    if not broadcaster:
        return ()
    return (
        (
            "7TV",
            f"https://7tv.io/v3/users/twitch/{broadcaster}",
            parse_7tv_emotes,
        ),
        (
            "BTTV",
            f"https://api.betterttv.net/3/cached/users/twitch/{broadcaster}",
            parse_bttv_emotes,
        ),
        (
            "FFZ",
            f"https://api.frankerfacez.com/v1/room/id/{broadcaster}",
            parse_ffz_emotes,
        ),
    )


def _read_json_limited(response: httpx.Response, max_bytes: int) -> Any:
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"ответ больше {max_bytes} байт")
        chunks.append(chunk)
    return json.loads(b"".join(chunks).decode("utf-8"))


def _fetch_provider(
    name: str,
    url: str,
    parser: Callable[[Any], set[str]],
    *,
    timeout: float,
    transport: Any,
    max_bytes: int,
) -> tuple[set[str] | None, str | None]:
    headers = {"User-Agent": f"TwitchTTS/{__version__}"}
    try:
        with httpx.Client(
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
            headers=headers,
        ) as client:
            with client.stream("GET", url) as response:
                if response.status_code != 200:
                    return None, f"{name}: HTTP {response.status_code}"
                payload = _read_json_limited(response, max_bytes)
        return parser(payload), None
    except Exception as exc:  # noqa: BLE001
        return None, f"{name}: {exc}"


def fetch_emote_codes(
    broadcaster_id: str,
    *,
    timeout: float = EMOTE_TIMEOUT_SEC,
    transport: Any = None,
    max_bytes: int = EMOTE_MAX_BYTES,
) -> tuple[set[str], int, list[str]]:
    """Загрузить наборы смайлов канала. Возвращает (коды, число успешных API, ошибки)."""
    sources = emote_source_urls(broadcaster_id)
    codes: set[str] = set()
    if not sources:
        return codes, 0, ["нет broadcaster_user_id"]
    succeeded = 0
    errors: list[str] = []
    with ThreadPoolExecutor(
        max_workers=min(3, len(sources)), thread_name_prefix="tts-emotes"
    ) as pool:
        futures = [
            (
                name,
                pool.submit(
                    _fetch_provider,
                    name,
                    url,
                    parser,
                    timeout=timeout,
                    transport=transport,
                    max_bytes=max_bytes,
                ),
            )
            for name, url, parser in sources
        ]
        for name, future in futures:
            try:
                parsed, error = future.result()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}: {exc}")
                continue
            if error is not None:
                errors.append(error)
                continue
            if parsed:
                codes.update(parsed)
            succeeded += 1
    return codes, succeeded, errors


class EmoteCatalog:
    """Потокобезопасный кэш кодов сторонних смайлов с фоновым обновлением."""

    def __init__(
        self,
        log: Any = None,
        *,
        transport: Any = None,
        timeout: float = EMOTE_TIMEOUT_SEC,
        ttl_sec: float = EMOTE_TTL_SEC,
        retry_sec: float = EMOTE_RETRY_SEC,
    ) -> None:
        self._log = log
        self._transport = transport
        self._timeout = float(timeout)
        self._ttl_sec = float(ttl_sec)
        self._retry_sec = float(retry_sec)
        self._lock = threading.Lock()
        self._broadcaster_id = ""
        self._codes: frozenset[str] = frozenset()
        self._fetched_at = 0.0
        self._next_attempt_at = 0.0
        self._refreshing = False
        self._thread: threading.Thread | None = None

    def set_broadcaster_id(self, broadcaster_id: str) -> None:
        value = str(broadcaster_id or "").strip()
        with self._lock:
            if value == self._broadcaster_id:
                return
            self._broadcaster_id = value
            self._codes = frozenset()
            self._fetched_at = 0.0
            self._next_attempt_at = 0.0

    def codes(self) -> frozenset[str]:
        with self._lock:
            return self._codes

    def ensure_refresh(self) -> None:
        now = time.time()
        with self._lock:
            if not self._broadcaster_id or self._refreshing:
                return
            if self._codes and now - self._fetched_at < self._ttl_sec:
                return
            if now < self._next_attempt_at:
                return
            self._refreshing = True
            broadcaster_id = self._broadcaster_id
            self._thread = threading.Thread(
                target=self._refresh_worker,
                args=(broadcaster_id,),
                name="tts-emotes",
                daemon=True,
            )
            self._thread.start()

    def refresh_now(self) -> frozenset[str]:
        """Синхронно обновить кэш (для тестов и ручного вызова)."""
        with self._lock:
            broadcaster_id = self._broadcaster_id
        if not broadcaster_id:
            return frozenset()
        self._fetch_and_store(broadcaster_id)
        return self.codes()

    def _refresh_worker(self, broadcaster_id: str) -> None:
        try:
            self._fetch_and_store(broadcaster_id)
        finally:
            with self._lock:
                self._refreshing = False

    def _fetch_and_store(self, broadcaster_id: str) -> None:
        codes, succeeded, errors = fetch_emote_codes(
            broadcaster_id,
            timeout=self._timeout,
            transport=self._transport,
        )
        now = time.time()
        with self._lock:
            if broadcaster_id == self._broadcaster_id:
                self._codes = frozenset(codes)
                self._fetched_at = now
                self._next_attempt_at = now + (
                    self._ttl_sec if succeeded > 0 else self._retry_sec
                )
        if self._log is None:
            return
        if succeeded > 0 and codes:
            self._log.info(
                "[бот] смайлы 7TV/BTTV/FFZ: загружено %d кодов", len(codes)
            )
        elif succeeded > 0:
            self._log.info("[бот] смайлы 7TV/BTTV/FFZ: набор канала пуст")
        else:
            detail = "; ".join(errors[:3]) or "нет ответа"
            self._log.warning(
                "[бот] смайлы 7TV/BTTV/FFZ не загружены (%s) — работают только смайлы Twitch",
                detail,
            )
