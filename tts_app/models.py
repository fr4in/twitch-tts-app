"""Доменные типы приложения."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class ChatMessage:
    message_id: str
    nick: str
    display_name: str
    text: str
    is_broadcaster: bool = False
    is_mod: bool = False
    is_vip: bool = False
    is_subscriber: bool = False
    is_first_msg: bool = False
    mentions: list[str] = field(default_factory=list)
    reply_to: Optional[str] = None
    emote_spans: list[tuple[int, int]] = field(default_factory=list)


@dataclass
class UserEntry:
    nick: str
    level: str = "whitelist"
    voice: Optional[str] = None
    speak_nick: bool = False
    no_command: bool = False
    blocked: bool = False

    def to_dict(self) -> dict:
        return {
            "nick": self.nick,
            "level": self.level,
            "voice": self.voice,
            "speak_nick": bool(self.speak_nick),
            "no_command": bool(self.no_command),
            "blocked": bool(self.blocked),
        }


@dataclass
class Decision:
    accepted: bool
    reason: str
    silent: bool = False
    log_lines: list[str] = field(default_factory=list)
    nick: str = ""
    level: str = ""
    voice: str = ""
    tts_text: str = ""
    speak_text: str = ""
    truncated: bool = False
    reason_text: str = ""
    text_segments: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class TtsJob:
    id: str
    message_id: str
    nick: str
    display_name: str
    level: str
    voice: str
    text: str
    created_at: float
    status: str = "queued"
    error: str | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event, compare=False, repr=False)
