"""Фильтры допуска сообщений: reply/упоминания, смайлы, стоп-слова, повторы.

Чистые функции без сети и Twitch — смайлы Twitch приходят как диапазоны из
`message.fragments`, коды 7TV/BTTV/FFZ передаются снаружи, а состояние серий
сообщений хранится в `ChatFilterState`.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Iterable

from .models import ChatMessage

FILTER_REASON_REPLY = "Ответ другому зрителю"
FILTER_REASON_MENTION = "Упоминание другого зрителя"
FILTER_REASON_ONLY_EMOTES = "Только смайлы"
FILTER_REASON_ONLY_STOP_WORDS = "Только стоп-слова"
FILTER_REASON_EMOTES_AND_STOP_WORDS = "Только смайлы и стоп-слова"

_PUNCT = "\"'`.,!?;:()[]{}<>«»„“”‘’…—–-"
_TOKEN_RE = re.compile(r"\S+", re.UNICODE)


def mask_spans(text: str, spans: Iterable[tuple[int, int]]) -> str:
    """Заменить диапазоны символов пробелами, сохранив длину строки."""
    if not text:
        return ""
    chars = list(text)
    length = len(chars)
    for start, end in spans:
        left = max(0, min(length, int(start)))
        right = max(left, min(length, int(end)))
        for index in range(left, right):
            chars[index] = " "
    return "".join(chars)


def strip_native_emotes(
    text: str, spans: Iterable[tuple[int, int]], text_start: int
) -> tuple[str, bool]:
    """Вырезать смайлы Twitch из фрагмента `text`, начинающегося со смещения `text_start`."""
    if not text:
        return "", False
    relative: list[tuple[int, int]] = []
    end = text_start + len(text)
    for span_start, span_end in spans:
        left = max(int(span_start), text_start)
        right = min(int(span_end), end)
        if right > left:
            relative.append((left - text_start, right - text_start))
    if not relative:
        return " ".join(text.split()), False
    masked = mask_spans(text, relative)
    return " ".join(masked.split()), True


def strip_token_punct(token: str) -> str:
    return token.strip(_PUNCT)


def apply_word_filters(
    text: str,
    *,
    emote_codes: Iterable[str] | None = None,
    stop_words: Iterable[str] | None = None,
) -> tuple[str, bool, bool]:
    """Удалить коды сторонних смайлов (с учётом регистра) и стоп-слова (без регистра)."""
    emote_set = set(emote_codes or ())
    stop_set = set(stop_words or ())
    kept: list[str] = []
    emote_removed = False
    stop_removed = False
    for raw in _TOKEN_RE.findall(text or ""):
        core = strip_token_punct(raw)
        if core and emote_set and core in emote_set:
            emote_removed = True
            continue
        if core and stop_set and core.lower() in stop_set:
            stop_removed = True
            continue
        kept.append(raw)
    return " ".join(kept), emote_removed, stop_removed


def repeated_token_run(text: str) -> tuple[str, int]:
    """Самый длинный подряд идущий повтор одного токена (без регистра и пунктуации)."""
    tokens = [
        core
        for core in (strip_token_punct(raw).lower() for raw in _TOKEN_RE.findall(text or ""))
        if core
    ]
    best_token = ""
    best_count = 0
    current_token = ""
    current_count = 0
    for token in tokens:
        if token == current_token:
            current_count += 1
        else:
            current_token = token
            current_count = 1
        if current_count > best_count:
            best_token = token
            best_count = current_count
    return best_token, best_count


def normalize_message_text(text: str) -> str:
    """Нормализовать текст для серии повторов: схлопнуть подряд идущие одинаковые токены."""
    out: list[str] = []
    for raw in _TOKEN_RE.findall(text or ""):
        core = strip_token_punct(raw).lower()
        if not core:
            continue
        if not out or out[-1] != core:
            out.append(core)
    return " ".join(out)


def plural_ru(number: int, one: str, few: str, many: str) -> str:
    value = abs(int(number)) % 100
    if 11 <= value <= 14:
        return many
    last = value % 10
    if last == 1:
        return one
    if 2 <= last <= 4:
        return few
    return many


@dataclass
class _RepeatRecord:
    normalized: str
    count: int
    last_at: float


class ChatFilterState:
    """Память последних сообщений по никам для фильтра одинаковых сообщений подряд."""

    def __init__(self, max_entries: int = 2000) -> None:
        self._max_entries = max(1, int(max_entries))
        self._lock = threading.Lock()
        self._records: OrderedDict[str, _RepeatRecord] = OrderedDict()

    def reset(self) -> None:
        with self._lock:
            self._records.clear()

    def observe(
        self, nick: str, normalized: str, now: float, window_sec: float
    ) -> int:
        key = (nick or "").strip().lower()
        if not key or not normalized:
            return 0
        with self._lock:
            record = self._records.get(key)
            if (
                record is not None
                and record.normalized == normalized
                and now - record.last_at <= float(window_sec)
            ):
                record.count += 1
                record.last_at = now
                count = record.count
                self._records.move_to_end(key)
            else:
                record = _RepeatRecord(normalized=normalized, count=1, last_at=now)
                self._records[key] = record
                self._records.move_to_end(key)
                count = record.count
            while len(self._records) > self._max_entries:
                self._records.popitem(last=False)
            return count


def direction_filter_reason(msg: ChatMessage, cfg: Any) -> str | None:
    """Причина пропуска по reply/упоминанию или None."""
    filters = cfg.chat_filters
    if not (filters.skip_replies_to_others or filters.skip_mentions_of_others):
        return None
    streamer = str(getattr(cfg, "channel", "") or "").strip().lower()
    self_nick = (msg.nick or "").strip().lower()
    mentions = [str(item).strip().lower() for item in (msg.mentions or []) if str(item).strip()]
    reply_to = str(msg.reply_to or "").strip().lower()
    if (
        filters.allow_streamer_exception
        and streamer
        and (reply_to == streamer or streamer in mentions)
    ):
        return None
    if filters.skip_replies_to_others and reply_to and reply_to != self_nick:
        return f"{FILTER_REASON_REPLY}: @{reply_to}"
    if filters.skip_mentions_of_others:
        others = [
            login
            for login in mentions
            if login != self_nick
            and not (filters.allow_streamer_exception and streamer and login == streamer)
        ]
        if others:
            return f"{FILTER_REASON_MENTION}: @{others[0]}"
    return None
