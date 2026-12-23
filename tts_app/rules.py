"""Правила допуска сообщений: роли, whitelist, кулдауны, лимиты, выбор голоса.

Здесь только чистые функции — их легко тестировать без Twitch и звука.
"""

from __future__ import annotations

import random
from typing import Iterable

from .config import Config
from .models import ChatMessage, Decision, UserEntry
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
    has_command = lower_text.startswith(lower_command) and (
        len(lower_text) == len(lower_command) or lower_text[len(lower_command)].isspace()
    )

    user_no_command = bool(user_entry.no_command) if user_entry else False
    first_msg_no_command = bool(cfg.special_rules.first_msg_without_command and msg.is_first_msg)
    accepts_without_command = user_no_command or first_msg_no_command
    all_messages = bool(cfg.all_messages.enabled)
    plain_all = all_messages and not has_command

    if not has_command and not accepts_without_command and not plain_all:
        return Decision(accepted=False, reason="no_command", silent=True)

    if not accepts_without_command and not can_use_command(msg, cfg, user_entry):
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

    cooldown = int(cfg.cooldown.get(level, 15))
    last = float(last_used.get(nick.lower(), 0.0))
    remaining = cooldown - (now - last)
    if remaining > 0:
        return Decision(
            accepted=False,
            reason="cooldown",
            log_lines=[f"[бот] {nick}: кулдаун {remaining:.0f}с, пропущено"],
            reason_text=f"Кулдаун: осталось {remaining:.0f} с",
        )

    args = text[len(command):].strip() if has_command else text.strip()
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
    log_lines: list[str] = []
    explicit_voice = False

    if has_command and len(parts) > 1 and normalize_voice_alias(parts[0]) in voices:
        voice_alias = normalize_voice_alias(parts[0])
        tts_text = parts[1].strip()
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

    max_chars = max(1, int(cfg.max_chars.get(level, 80)))
    truncated = False
    if len(tts_text) > max_chars:
        tts_text = tts_text[:max_chars]
        truncated = True
        log_lines.append(f"[бот] {nick}: текст обрезан до {max_chars} символов")

    speak_text = tts_text
    if should_add_nick_prefix(msg, cfg, user_entry):
        speak_text = f"{nick} пишет: {tts_text}"

    log_lines.append(f"[бот] {nick} [{level}]: {voice_alias} — {tts_text}")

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
    )
