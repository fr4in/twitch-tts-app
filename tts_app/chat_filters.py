"""Фильтры допуска сообщений: reply/упоминания, смайлы, стоп-слова, повторы.

Чистые функции без сети и Twitch — смайлы Twitch приходят как диапазоны из
`message.fragments`, коды 7TV/BTTV/FFZ передаются снаружи, а состояние серий
сообщений хранится в `ChatFilterState`.
"""

from __future__ import annotations

import re
import threading
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Iterable

from .models import ChatMessage

FILTER_REASON_REPLY = "Ответ другому зрителю"
FILTER_REASON_MENTION = "Упоминание другого зрителя"
FILTER_REASON_ONLY_EMOTES = "Только смайлы"
FILTER_REASON_ONLY_STOP_WORDS = "Только стоп-слова"
FILTER_REASON_EMOTES_AND_STOP_WORDS = "Только смайлы и стоп-слова"

_PUNCT = "\"'`.,!?;:()[]{}<>«»„“”‘’…—–-"
_TOKEN_RE = re.compile(r"\S+", re.UNICODE)


def strip_token_punct(token: str) -> str:
    return token.strip(_PUNCT)


def is_cyrillic_word_emote(code: str) -> bool:
    """Код смайла из одних кириллических букв — обычно обычное русское слово (например, «ВСЁ»)."""
    if not code or not code.isalpha():
        return False
    return all("CYRILLIC" in unicodedata.name(char, "") for char in code)


def clean_invisible(text: str) -> str:
    """Убрать невидимые служебные символы (Twitch добавляет U+034F, есть ZWJ/ZWSP и т.п.)."""
    if not text:
        return ""
    out: list[str] = []
    for char in text:
        if char == "\u034f":
            continue
        category = unicodedata.category(char)
        if category == "Cf":
            continue
        if category == "Cc":
            if char.isspace():
                out.append(" ")
            continue
        out.append(char)
    return "".join(out)


@dataclass
class FilteredText:
    """Результат текстовых фильтров: текст для синтеза и сегменты для UI/логов."""

    text: str
    segments: list[dict[str, Any]] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    emote_removed: bool = False
    stop_removed: bool = False


def filter_text(
    text: str,
    *,
    text_start: int = 0,
    emote_spans: Iterable[tuple[int, int]] = (),
    strip_emotes: bool = False,
    emote_codes: Iterable[str] | None = None,
    stop_words: Iterable[str] | None = None,
) -> FilteredText:
    """Вырезать смайлы и стоп-слова, сохранив сегменты исходного текста.

    `emote_spans` заданы в координатах исходного сообщения, `text_start` — смещение
    переданного фрагмента (текста без команды и голоса). Коды сторонних смайлов
    сравниваются с учётом регистра, стоп-слова — без учёта регистра.
    """
    emote_set = set(emote_codes or ()) if strip_emotes else set()
    stop_set = set(stop_words or ())
    relative_spans: list[tuple[int, int]] = []
    if strip_emotes:
        end = text_start + len(text or "")
        for span_start, span_end in emote_spans:
            left = max(int(span_start), text_start)
            right = min(int(span_end), end)
            if right > left:
                relative_spans.append((left - text_start, right - text_start))

    kept: list[str] = []
    segments: list[dict[str, Any]] = []
    dropped: list[str] = []
    emote_removed = False
    stop_removed = False
    for match in _TOKEN_RE.finditer(text or ""):
        raw = clean_invisible(match.group(0)).strip()
        if not raw:
            continue
        token_start, token_end = match.span()
        core = strip_token_punct(raw)
        is_emote = False
        if strip_emotes:
            if any(left < token_end and token_start < right for left, right in relative_spans):
                is_emote = True
            elif (
                core
                and core in emote_set
                and not is_cyrillic_word_emote(core)
            ):
                is_emote = True
        if is_emote:
            emote_removed = True
            dropped.append(raw)
            segments.append({"text": raw, "spoken": False})
            continue
        if core and stop_set and core.lower() in stop_set:
            stop_removed = True
            dropped.append(raw)
            segments.append({"text": raw, "spoken": False})
            continue
        kept.append(raw)
        segments.append({"text": raw, "spoken": True})
    return FilteredText(
        text=" ".join(kept),
        segments=segments,
        dropped=dropped,
        emote_removed=emote_removed,
        stop_removed=stop_removed,
    )


def format_dropped_tokens(tokens: Iterable[str], limit: int = 160) -> str:
    counts: dict[str, int] = {}
    for token in tokens:
        if token:
            counts[token] = counts.get(token, 0) + 1
    parts = [f"{token} ×{count}" if count > 1 else token for token, count in counts.items()]
    text = ", ".join(parts)
    if len(text) > limit:
        text = text[: max(1, limit - 1)].rstrip() + "…"
    return text


def _normalized_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(clean_invisible(text or "")):
        core = strip_token_punct(raw).lower()
        if core:
            tokens.append(core)
    return tokens


@dataclass(frozen=True)
class RepeatedBlock:
    tokens: tuple[str, ...]
    count: int

    @property
    def phrase(self) -> str:
        return " ".join(self.tokens)


def _find_repetition(tokens: list[str]) -> tuple[int, int, int] | None:
    """Найти повторяющийся блок подряд: (start, period, count) с максимальным count."""
    n = len(tokens)
    best: tuple[int, int, int, int] | None = None  # start, period, count, span
    for period in range(1, n // 2 + 1):
        i = 0
        while i + period < n:
            if tokens[i] != tokens[i + period]:
                i += 1
                continue
            j = i + 1
            while j + period < n and tokens[j] == tokens[j + period]:
                j += 1
            q = j - i
            count = q // period + 1
            if count >= 2:
                span = count * period
                if best is None or (count, span) > (best[2], best[3]):
                    best = (i, period, count, span)
            i = j
    if best is None:
        return None
    return best[0], best[1], best[2]


def find_repeated_block(text: str) -> RepeatedBlock | None:
    """Самый выраженный подряд идущий повтор слова или фразы (без регистра и пунктуации)."""
    tokens = _normalized_tokens(text)
    found = _find_repetition(tokens)
    if found is None:
        return None
    start, period, count = found
    return RepeatedBlock(tuple(tokens[start : start + period]), count)


def _collapse_repetitions(tokens: list[str]) -> list[str]:
    result: list[str] = []
    for token in tokens:
        if not result or result[-1] != token:
            result.append(token)
    while True:
        n = len(result)
        best: tuple[int, int, int, int] | None = None  # start, period, count, span
        for period in range(1, n // 2 + 1):
            i = 0
            while i + period < n:
                if result[i] != result[i + period]:
                    i += 1
                    continue
                j = i + 1
                while j + period < n and result[j] == result[j + period]:
                    j += 1
                q = j - i
                count = q // period + 1
                if count >= 2:
                    span = count * period
                    if (
                        best is None
                        or span > best[3]
                        or (span == best[3] and i < best[0])
                    ):
                        best = (i, period, count, span)
                i = j
        if best is None:
            return result
        start, period, _count, span = best
        result[start : start + span] = result[start : start + period]


def normalize_message_text(text: str) -> str:
    """Нормализовать текст для серии повторов: схлопнуть повторы слов и фраз."""
    return " ".join(_collapse_repetitions(_normalized_tokens(text)))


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
