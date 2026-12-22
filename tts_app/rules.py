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


def can_use_command(msg: ChatMessage, cfg: Config, user_entry: UserEntry | None) -> bool:
    if msg.is_broadcaster:
        return True
    if user_entry is not None:
        return True
    role = dynamic_role(msg)
    return bool(getattr(cfg.allow_roles, role, False))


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
    has_command = text.lower().startswith(command.lower())

    user_no_command = bool(user_entry.no_command) if user_entry else False
    first_msg_no_command = bool(cfg.special_rules.first_msg_without_command and msg.is_first_msg)
    accepts_without_command = user_no_command or first_msg_no_command
    all_messages = bool(cfg.all_messages.enabled)
    plain_all = all_messages and not has_command

    if not has_command and not accepts_without_command and not plain_all:
        return Decision(accepted=False, reason="no_command", silent=True)

    if not accepts_without_command and not can_use_command(msg, cfg, user_entry):
        if plain_all:
            # В режиме «все сообщения» чужие роли без доступа пропускаем тихо,
            # чтобы не забивать лог на каждый сообщение чата.
            return Decision(accepted=False, reason="no_permission", silent=True)
        return Decision(
            accepted=False,
            reason="no_permission",
            log_lines=[f"[бот] {nick}: нет прав на отправку команды, пропущено"],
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
        )

    args = text[len(command):].strip() if has_command else text.strip()
    if not args:
        return Decision(accepted=False, reason="empty", silent=True)

    parts = args.split(" ", 1) if has_command else [args]

    user_voice = normalize_voice_alias(user_entry.voice) if user_entry and user_entry.voice else ""
    fallback_voice = normalize_voice_alias(cfg.default_voice)
    if fallback_voice not in voices:
        ordered = sorted(voices)
        fallback_voice = "f1" if "f1" in voices else (ordered[0] if ordered else "")

    voice_alias = ""
    tts_text = args
    log_lines: list[str] = []

    if has_command and len(parts) > 1 and normalize_voice_alias(parts[0]) in voices:
        voice_alias = normalize_voice_alias(parts[0])
        tts_text = parts[1].strip()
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
            if picked:
                voice_alias = picked
            else:
                voice_alias = fallback_voice
                if voices:
                    log_lines.append(
                        "[бот] случайный голос недоступен: нет голосов, использую голос по умолчанию"
                    )
        else:
            voice_alias = fallback_voice
        tts_text = args

    if msg.is_first_msg:
        if cfg.special_rules.first_msg_random:
            picked = pick_random(random_pool)
            if picked:
                voice_alias = picked
            elif voices:
                log_lines.append(
                    "[бот] случайный голос для первого сообщения недоступен: нет голосов, оставляю обычный выбор"
                )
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

    max_chars = int(cfg.max_chars.get(level, 80))
    truncated = False
    if max_chars > 0 and len(tts_text) > max_chars:
        tts_text = tts_text[:max_chars]
        truncated = True
        log_lines.append(f"[бот] {nick}: текст обрезан до {max_chars} символов")

    speak_text = tts_text
    if cfg.speak_nick_prefix and user_entry and user_entry.speak_nick:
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
