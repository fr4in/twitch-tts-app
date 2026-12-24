"""Правила допуска сообщений: роли, whitelist, кулдауны, лимиты, выбор голоса.

Здесь только чистые функции — их легко тестировать без Twitch и звука.
"""

from __future__ import annotations

import random
from collections.abc import Iterable
from typing import Any

from .chat_filters import (
    FILTER_REASON_EMOTES_AND_STOP_WORDS,
    FILTER_REASON_ONLY_EMOTES,
    FILTER_REASON_ONLY_STOP_WORDS,
    ChatFilterState,
    clean_invisible,
    direction_filter_reason,
    filter_text,
    find_repeated_block,
    format_dropped_tokens,
    normalize_message_text,
    plural_ru,
)
from .config import Config
from .models import ChatMessage, Decision, UserEntry
from .text_norm import normalize_for_tts
from .voice_aliases import normalize_voice_alias


def dynamic_role(msg: ChatMessage) -> str:
    if msg.is_broadcaster:
        return "broadcaster"
    if msg.is_mod:
        return "mod"
    if msg.is_vip:
        return "vip"
    if msg.is_subscriber:
        return "subscriber"
    return "all"


def effective_level(msg: ChatMessage, user_entry: UserEntry | None) -> str:
    """Приоритет: broadcaster > mod > whitelist > vip > subscriber > all."""
    if msg.is_broadcaster:
        return "broadcaster"
    if msg.is_mod:
        return "mod"
    if user_entry is not None:
        return user_entry.level or "whitelist"
    if msg.is_vip:
        return "vip"
    if msg.is_subscriber:
        return "subscriber"
    return "all"


_ROLE_TITLES = {
    "all": "зритель без роли",
    "subscriber": "подписчик",
    "vip": "VIP",
    "mod": "модератор",
    "broadcaster": "стример",
}


def can_use_command(msg: ChatMessage, cfg: Config, user_entry: UserEntry | None) -> bool:
    if msg.is_broadcaster:
        return True
    if user_entry is not None:
        return True
    if cfg.allow_roles.all:
        return True
    role = dynamic_role(msg)
    return bool(getattr(cfg.allow_roles, role, False))


def should_add_nick_prefix(
    msg: ChatMessage, cfg: Config, user_entry: UserEntry | None
) -> bool:
    rules = cfg.nick_prefix
    if rules.everyone:
        return True
    if user_entry is not None and (user_entry.speak_nick or rules.whitelist):
        return True
    if rules.broadcaster and msg.is_broadcaster:
        return True
    if rules.mod and msg.is_mod:
        return True
    if rules.vip and msg.is_vip:
        return True
    if rules.subscriber and msg.is_subscriber:
        return True
    return False


def evaluate_message(
    msg: ChatMessage,
    cfg: Config,
    user_entry: UserEntry | None,
    available_voices: Iterable[str],
    last_used: dict[str, float],
    now: float,
    *,
    rng: random.Random | None = None,
    filter_state: ChatFilterState | None = None,
    emote_codes: Iterable[str] | None = None,
    channel_points: bool = False,
) -> Decision:
    voices = {normalize_voice_alias(v) for v in available_voices}
    voices.discard("")
    # В случайный выбор входят все доступные голоса: локальные и подключённые облачные.
    random_pool = sorted(voices)

    def pick_random(pool: list[str]) -> str:
        if not pool:
            return ""
        return (rng or random).choice(pool)

    command = cfg.command.strip() or "!tts"
    text = msg.text or ""
    nick = msg.nick
    lower_text = text.lower()
    lower_command = command.lower()
    has_command = not channel_points and lower_text.startswith(lower_command) and (
        len(lower_text) == len(lower_command) or lower_text[len(lower_command)].isspace()
    )

    user_no_command = bool(user_entry.no_command) if user_entry else False
    first_msg_no_command = bool(cfg.special_rules.first_msg_without_command and msg.is_first_msg)
    accepts_without_command = channel_points or user_no_command or first_msg_no_command
    all_messages = bool(cfg.all_messages.enabled)
    plain_all = all_messages and not has_command

    if not has_command and not accepts_without_command and not plain_all:
        return Decision(accepted=False, reason="no_command", silent=True)

    if user_entry is not None and user_entry.blocked:
        return Decision(
            accepted=False,
            reason="blocked",
            reason_text="Озвучка запрещена (настройка пользователя)",
            level=effective_level(msg, user_entry),
        )

    if not channel_points and not accepts_without_command and not can_use_command(msg, cfg, user_entry):
        role_title = _ROLE_TITLES.get(dynamic_role(msg), dynamic_role(msg))
        reason_text = f"Нет доступа: {role_title}"
        if plain_all:
            # В режиме «все сообщения» чужие роли без доступа не озвучиваем;
            # причина фиксируется в истории, а лог ограничивается по частоте.
            return Decision(
                accepted=False,
                reason="no_permission",
                silent=True,
                reason_text=reason_text,
            )
        return Decision(
            accepted=False,
            reason="no_permission",
            log_lines=[f"[бот] {nick}: нет прав на отправку команды, пропущено"],
            reason_text=reason_text,
        )

    level = effective_level(msg, user_entry)
    filters = cfg.chat_filters

    direction_reason = direction_filter_reason(msg, cfg)
    if direction_reason is not None:
        return Decision(
            accepted=False,
            reason="chat_filter",
            reason_text=direction_reason,
            level=level,
        )

    if has_command:
        raw_args = text[len(command):]
        args_left = len(raw_args) - len(raw_args.lstrip())
        args = raw_args.strip()
        args_start = len(command) + args_left
    else:
        args_left = len(text) - len(text.lstrip())
        args = text.strip()
        args_start = args_left
    if not args:
        return Decision(accepted=False, reason="empty", silent=True)

    parts = args.split(None, 1) if has_command else [args]

    user_voice = normalize_voice_alias(user_entry.voice) if user_entry and user_entry.voice else ""
    fallback_voice = normalize_voice_alias(cfg.default_voice)
    if fallback_voice not in voices:
        ordered = sorted(voices)
        fallback_voice = "f1" if "f1" in voices else (ordered[0] if ordered else "")

    voice_alias = ""
    tts_text = args
    tts_start = args_start
    log_lines: list[str] = []
    explicit_voice = False

    if has_command and len(parts) > 1 and normalize_voice_alias(parts[0]) in voices:
        voice_alias = normalize_voice_alias(parts[0])
        tts_text = parts[1].strip()
        tts_start = args_start + max(0, args.find(parts[1], len(parts[0])))
        explicit_voice = True
        if not tts_text:
            return Decision(accepted=False, reason="empty", silent=True)
    else:
        if user_voice and user_voice not in voices:
            log_lines.append(f"[бот] {nick}: персональный голос {user_entry.voice} недоступен, использую дефолт")
            user_voice = ""
        if user_voice:
            voice_alias = user_voice
        elif cfg.default_voice_random:
            picked = pick_random(random_pool)
            voice_alias = picked or fallback_voice
        else:
            voice_alias = fallback_voice
        tts_text = args

    # Голос первого сообщения — только если не выбран явно в команде и нет персонального голоса.
    if msg.is_first_msg and not explicit_voice and not user_voice:
        if cfg.special_rules.first_msg_random:
            picked = pick_random(random_pool)
            if picked:
                voice_alias = picked
        else:
            override = normalize_voice_alias(cfg.special_rules.first_msg_voice)
            if override and override in voices:
                voice_alias = override

    if not voice_alias:
        return Decision(
            accepted=False,
            reason="no_voices",
            log_lines=log_lines + ["[бот] нет доступных голосов TTS"],
        )

    original_body = tts_text
    third_party_codes: Iterable[str] = (
        emote_codes or ()
        if filters.strip_emotes and filters.third_party_emote_sets
        else ()
    )
    stop_words: Iterable[str] = filters.stop_words or ()
    tts_segments: list[dict[str, Any]] = []
    dropped_tokens: list[str] = []
    emote_removed = False
    stop_removed = False
    if filters.strip_emotes or stop_words:
        filtered = filter_text(
            original_body,
            text_start=tts_start,
            emote_spans=msg.emote_spans,
            strip_emotes=filters.strip_emotes,
            emote_codes=third_party_codes,
            stop_words=stop_words,
        )
        tts_text = filtered.text
        tts_segments = filtered.segments
        dropped_tokens = filtered.dropped
        emote_removed = filtered.emote_removed
        stop_removed = filtered.stop_removed
    else:
        tts_text = clean_invisible(tts_text).strip()
    display_body = (
        " ".join(str(segment["text"]) for segment in tts_segments)
        if tts_segments
        else clean_invisible(original_body).strip()
    )

    if not tts_text:
        if emote_removed and stop_removed:
            reason = FILTER_REASON_EMOTES_AND_STOP_WORDS
        elif emote_removed:
            reason = FILTER_REASON_ONLY_EMOTES
        elif stop_removed:
            reason = FILTER_REASON_ONLY_STOP_WORDS
        else:
            return Decision(accepted=False, reason="empty", silent=True)
        return Decision(
            accepted=False,
            reason="chat_filter",
            reason_text=reason,
            level=level,
            tts_text=display_body,
            text_segments=tts_segments,
        )

    skip_repeated_token = (
        cfg.channel_points.skip_repeated_token
        if channel_points
        else filters.skip_repeated_token
    )
    if skip_repeated_token:
        block = find_repeated_block(tts_text)
        if block is not None and block.count >= filters.repeat_token_limit:
            times = plural_ru(block.count, "раз", "раза", "раз")
            if len(block.tokens) == 1:
                reason_text = (
                    f"Повтор слова/смайла подряд ({block.count} {times})"
                )
            else:
                phrase = block.phrase
                if len(phrase) > 60:
                    phrase = phrase[:59].rstrip() + "…"
                reason_text = f"Повтор фразы «{phrase}» ({block.count} {times})"
            return Decision(
                accepted=False,
                reason="chat_filter",
                reason_text=reason_text,
                level=level,
                tts_text=tts_text,
                text_segments=tts_segments if dropped_tokens else [],
            )

    skip_consecutive = (
        cfg.channel_points.skip_consecutive_repeats
        if channel_points
        else filters.skip_consecutive_repeats
    )
    if skip_consecutive and filter_state is not None:
        normalized = normalize_message_text(tts_text)
        count = filter_state.observe(
            nick, normalized, now, float(filters.repeat_window_sec)
        )
        if count >= filters.repeat_message_limit:
            return Decision(
                accepted=False,
                reason="chat_filter",
                reason_text=f"Повтор сообщения подряд ({count}-й раз)",
                level=level,
                tts_text=tts_text,
                text_segments=tts_segments if dropped_tokens else [],
            )

    if not channel_points:
        cooldown = int(cfg.cooldown.get(level, 15))
        last = float(last_used.get(nick.lower(), 0.0))
        remaining = cooldown - (now - last)
        if remaining > 0:
            return Decision(
                accepted=False,
                reason="cooldown",
                log_lines=[f"[бот] {nick}: кулдаун {remaining:.0f}с, пропущено"],
                reason_text=f"Кулдаун: осталось {remaining:.0f} с",
                level=level,
            )

    max_chars = max(1, int(cfg.max_chars.get(level, 80)))
    truncated = False
    if len(tts_text) > max_chars:
        tts_text = tts_text[:max_chars]
        truncated = True
        log_lines.append(f"[бот] {nick}: текст обрезан до {max_chars} символов")

    speak_body = normalize_for_tts(tts_text)
    speak_text = speak_body
    if should_add_nick_prefix(msg, cfg, user_entry):
        speak_text = f"{nick} пишет: {speak_body}"

    log_lines.append(f"[{'баллы' if channel_points else 'бот'}] {nick} [{level}]: {voice_alias} — {tts_text}")
    if dropped_tokens:
        log_lines.append(
            f"[бот] {nick}: не озвучено — {format_dropped_tokens(dropped_tokens)}"
        )

    return Decision(
        accepted=True,
        reason="ok",
        log_lines=log_lines,
        nick=nick,
        level=level,
        voice=voice_alias,
        tts_text=tts_text,
        speak_text=speak_text,
        truncated=truncated,
        text_segments=tts_segments if dropped_tokens else [],
    )
