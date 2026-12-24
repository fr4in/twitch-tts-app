"""Настройки приложения: Pydantic-модель, миграция старого config.json,
атомарное сохранение."""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import paths
from .secrets import decrypt_secret, encrypt_secret, is_encrypted
from .voice_aliases import normalize_voice_alias

DEFAULT_TWITCH_CLIENT_ID = "ygcckbrf7xfdmd12gwh2uxcyrn7r1h"
LEVELS = ["all", "subscriber", "vip", "mod", "broadcaster", "whitelist"]
DEFAULT_COOLDOWN = {"all": 15, "subscriber": 10, "vip": 8, "mod": 0, "broadcaster": 0, "whitelist": 5}
DEFAULT_MAX_CHARS = {"all": 80, "subscriber": 150, "vip": 150, "mod": 300, "broadcaster": 500, "whitelist": 200}
_CHANNEL_RE = re.compile(r"^[a-z0-9_]{1,25}$")


class AllowRoles(BaseModel):
    model_config = ConfigDict(extra="ignore")
    all: bool = False
    subscriber: bool = False
    vip: bool = False
    mod: bool = False


class AudioConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    output: Literal["device", "overlay"] = "device"
    device: str | None = None


class AudioFxConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: bool = False
    preset: Literal["level", "clean", "broadcast"] = "level"


class LatencyConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    warn_enabled: bool = True
    warn_ms: int = Field(default=3000, ge=100, le=60000)
    show_after_each: bool = False


class HotkeysConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: bool = False
    start: str = ""
    stop: str = ""
    skip: str = ""


class SpecialRules(BaseModel):
    model_config = ConfigDict(extra="ignore")
    first_msg_without_command: bool = False
    first_msg_voice: str = ""
    first_msg_random: bool = False


class AllMessagesConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: bool = False


class UpdatesConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    auto_check: bool = True
    auto_install: bool = False


class FastChatConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: bool = True
    threshold: int = Field(default=5, ge=1, le=1000)
    window_sec: int = Field(default=10, ge=1, le=300)
    pause_sec: int = Field(default=3, ge=0, le=120)
    max_queue: int = Field(default=5, ge=1, le=500)
    max_backlog_sec: float = Field(default=3.0, ge=0, le=120)


class ChannelPointsConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: bool = False
    reward_id: str = ""
    reward_title: str = ""
    skip_repeated_token: bool = True
    skip_consecutive_repeats: bool = True

    @field_validator("reward_id")
    @classmethod
    def _clean_reward_id(cls, value: Any) -> str:
        return str(value or "").strip()[:120]

    @field_validator("reward_title")
    @classmethod
    def _clean_reward_title(cls, value: Any) -> str:
        return str(value or "").strip()[:200]


class ChatFiltersConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    skip_replies_to_others: bool = False
    skip_mentions_of_others: bool = False
    allow_streamer_exception: bool = True
    strip_emotes: bool = False
    third_party_emote_sets: bool = True
    stop_words: list[str] = Field(default_factory=list)
    skip_repeated_token: bool = False
    repeat_token_limit: int = Field(default=3, ge=2, le=50)
    skip_consecutive_repeats: bool = False
    repeat_message_limit: int = Field(default=2, ge=2, le=100)
    repeat_window_sec: int = Field(default=30, ge=1, le=3600)

    @field_validator("stop_words", mode="before")
    @classmethod
    def _clean_stop_words(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            raw = [value]
        elif isinstance(value, (list, tuple, set)):
            raw = list(value)
        else:
            return []
        out: list[str] = []
        seen: set[str] = set()
        for item in raw:
            for word in re.split(r"[\s,]+", str(item or "").strip().lower()):
                if word and word not in seen:
                    seen.add(word)
                    out.append(word)
                    if len(out) >= 500:
                        return out
        return out


class NickPrefixConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    everyone: bool = False
    subscriber: bool = False
    vip: bool = False
    mod: bool = False
    broadcaster: bool = False
    whitelist: bool = False


def _normalize_level_map(
    values: dict[str, Any], defaults: dict[str, int], *, minimum: int = 0
) -> dict[str, int]:
    out = dict(defaults)
    for level in LEVELS:
        if level in values:
            try:
                out[level] = max(minimum, int(values[level]))
            except (TypeError, ValueError):
                pass
    return out


class Config(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: int = 2
    channel: str = ""
    command: str = "!tts"
    default_voice: str = "f1"
    default_voice_random: bool = False
    supertonic_speed: float = Field(default=0.9, ge=0.75, le=1.25)
    supertonic_speeds: dict[str, float] = Field(default_factory=dict)

    server_port: int = 52741

    twitch_client_id: str = DEFAULT_TWITCH_CLIENT_ID
    twitch_client_secret: str = ""
    auto_start: bool = True

    allow_roles: AllowRoles = Field(default_factory=AllowRoles)
    cooldown: dict[str, int] = Field(default_factory=lambda: dict(DEFAULT_COOLDOWN))
    max_chars: dict[str, int] = Field(default_factory=lambda: dict(DEFAULT_MAX_CHARS))
    nick_prefix: NickPrefixConfig = Field(default_factory=NickPrefixConfig)

    audio: AudioConfig = Field(default_factory=AudioConfig)
    audio_fx: AudioFxConfig = Field(default_factory=AudioFxConfig)
    latency: LatencyConfig = Field(default_factory=LatencyConfig)
    chat_filters: ChatFiltersConfig = Field(default_factory=ChatFiltersConfig)
    special_rules: SpecialRules = Field(default_factory=SpecialRules)
    all_messages: AllMessagesConfig = Field(default_factory=AllMessagesConfig)
    fast_chat: FastChatConfig = Field(default_factory=FastChatConfig)
    channel_points: ChannelPointsConfig = Field(default_factory=ChannelPointsConfig)
    updates: UpdatesConfig = Field(default_factory=UpdatesConfig)
    hotkeys: HotkeysConfig = Field(default_factory=HotkeysConfig)

    max_queue: int = 30

    @field_validator("channel")
    @classmethod
    def _clean_channel(cls, value: str) -> str:
        channel = str(value or "").strip().lstrip("#").lower()
        if channel and not _CHANNEL_RE.match(channel):
            raise ValueError("канал Twitch: латиница, цифры и подчёркивание, до 25 символов")
        return channel

    @field_validator("command")
    @classmethod
    def _clean_command(cls, value: str) -> str:
        value = str(value or "").strip() or "!tts"
        return value

    @field_validator("default_voice")
    @classmethod
    def _clean_voice(cls, value: str) -> str:
        return normalize_voice_alias(value) or "f1"

    @field_validator("cooldown")
    @classmethod
    def _clean_cooldown(cls, value: dict[str, Any]) -> dict[str, int]:
        return _normalize_level_map(value or {}, DEFAULT_COOLDOWN)

    @field_validator("max_chars")
    @classmethod
    def _clean_max_chars(cls, value: dict[str, Any]) -> dict[str, int]:
        return _normalize_level_map(value or {}, DEFAULT_MAX_CHARS, minimum=1)

    @field_validator("supertonic_speeds")
    @classmethod
    def _clean_supertonic_speeds(cls, value: dict[str, Any]) -> dict[str, float]:
        cleaned: dict[str, float] = {}
        for alias, speed in (value or {}).items():
            key = normalize_voice_alias(alias)
            if not key:
                continue
            number = float(speed)
            if not 0.75 <= number <= 1.25:
                raise ValueError("supertonic speed must be between 0.75 and 1.25")
            cleaned[key] = round(number, 2)
        return cleaned

    @field_validator("twitch_client_id")
    @classmethod
    def _clean_client_id(cls, value: str) -> str:
        return str(value or "").strip() or DEFAULT_TWITCH_CLIENT_ID

    @field_validator("twitch_client_secret")
    @classmethod
    def _clean_client_secret(cls, value: str) -> str:
        return str(value or "").strip()

    @field_validator("server_port")
    @classmethod
    def _clean_port(cls, value: int) -> int:
        value = int(value)
        if not 1 <= value <= 65535:
            raise ValueError("port out of range")
        return value

    @field_validator("max_queue")
    @classmethod
    def _clean_max_queue(cls, value: int) -> int:
        return max(1, min(int(value), 500))


def deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def migrate_legacy_config(data: dict[str, Any]) -> dict[str, Any]:
    """Превратить старый config.json (v1) в актуальную структуру."""
    defaults = Config().model_dump(mode="json")
    out = json.loads(json.dumps(defaults))

    if "channel" in data:
        out["channel"] = str(data.get("channel") or "").strip().lstrip("#").lower()
    if "command" in data:
        out["command"] = data.get("command") or "!tts"
    if "server_port" in data:
        try:
            out["server_port"] = int(data["server_port"])
        except (TypeError, ValueError):
            pass

    voice = normalize_voice_alias(data.get("default_voice"))
    if voice:
        out["default_voice"] = voice
    if "default_voice_random" in data:
        out["default_voice_random"] = bool(data["default_voice_random"])
    if "supertonic_speed" in data:
        try:
            out["supertonic_speed"] = min(1.25, max(0.75, float(data["supertonic_speed"])))
        except (TypeError, ValueError):
            pass
    if isinstance(data.get("supertonic_speeds"), dict):
        out["supertonic_speeds"] = data["supertonic_speeds"]

    if isinstance(data.get("cooldown"), dict):
        out["cooldown"] = _normalize_level_map(data["cooldown"], DEFAULT_COOLDOWN)
    if isinstance(data.get("max_chars"), dict):
        out["max_chars"] = _normalize_level_map(data["max_chars"], DEFAULT_MAX_CHARS, minimum=1)

    if isinstance(data.get("allow_roles"), dict):
        for role in ("all", "subscriber", "vip", "mod"):
            if role in data["allow_roles"]:
                out["allow_roles"][role] = bool(data["allow_roles"][role])

    if isinstance(data.get("hotkeys"), dict):
        for key in ("enabled", "start", "stop", "skip"):
            if key in data["hotkeys"]:
                out["hotkeys"][key] = data["hotkeys"][key]

    if isinstance(data.get("special_rules"), dict):
        rules = data["special_rules"]
        if "first_msg_without_command" in rules:
            out["special_rules"]["first_msg_without_command"] = bool(rules["first_msg_without_command"])
        if "first_msg_voice" in rules:
            out["special_rules"]["first_msg_voice"] = normalize_voice_alias(rules["first_msg_voice"])
        if "first_msg_random" in rules:
            out["special_rules"]["first_msg_random"] = bool(rules["first_msg_random"])

    mode = str(data.get("audio_output_mode") or "").strip().lower()
    if mode in ("localhost", "overlay"):
        out["audio"] = {"output": "overlay", "device": None}
    elif mode == "vb_cable":
        out["audio"] = {"output": "device", "device": "CABLE INPUT"}
    else:
        # app_capture, app_capture_winsound и всё остальное — системное устройство
        out["audio"] = {"output": "device", "device": None}

    out["version"] = 2
    return out


def _config_disk_payload(cfg: "Config") -> dict[str, Any]:
    payload = cfg.model_dump(mode="json")
    secret = payload.get("twitch_client_secret")
    if secret:
        payload["twitch_client_secret"] = encrypt_secret(str(secret))
    return payload


def public_config_dict(cfg: "Config") -> dict[str, Any]:
    """Конфиг для API/SSE: Twitch Client Secret никогда не возвращается."""
    payload = cfg.model_dump(mode="json")
    secret = str(payload.get("twitch_client_secret") or "")
    payload["twitch_client_secret"] = ""
    payload["twitch_client_secret_set"] = bool(secret)
    return payload


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


class ConfigStore:
    """Потокобезопасное хранилище настроек."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else paths.CONFIG_FILE
        self._lock = threading.RLock()
        self._cfg = self._load_initial()

    def _load_initial(self) -> Config:
        if not self.path.exists():
            return Config()
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raw = {}
        migrated = raw.get("version") != 2
        if migrated:
            raw = migrate_legacy_config(raw)
        secret_raw = raw.get("twitch_client_secret")
        if isinstance(secret_raw, str) and secret_raw:
            raw["twitch_client_secret"] = decrypt_secret(secret_raw)
        cfg = Config.model_validate(raw)
        plaintext_secret = (
            isinstance(secret_raw, str) and bool(secret_raw) and not is_encrypted(secret_raw)
        )
        if migrated or cfg.version != 2 or plaintext_secret:
            _atomic_write_json(self.path, _config_disk_payload(cfg))
        return cfg

    def get(self) -> Config:
        with self._lock:
            return self._cfg.model_copy(deep=True)

    def save(self, cfg: Config) -> Config:
        with self._lock:
            clean = Config.model_validate(cfg.model_dump(mode="json"))
            _atomic_write_json(self.path, _config_disk_payload(clean))
            self._cfg = clean
            return clean.model_copy(deep=True)

    def update(self, patch: dict[str, Any]) -> Config:
        with self._lock:
            merged = deep_merge(self._cfg.model_dump(mode="json"), patch or {})
            merged["version"] = 2
            return self.save(Config.model_validate(merged))
