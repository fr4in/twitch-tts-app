"""Авторизованный IRC-канал Twitch только ради настоящего тега first-msg.

EventSub channel.chat.message не отдаёт признак «первое сообщение зрителя» —
он есть только в IRC-теге `first-msg`. Клиент подключается к IRC под тем же
OAuth-аккаунтом (нужно право chat:read), читает теги `id` и `first-msg` и
складывает их в FirstMsgResolver. Сообщения EventSub сопоставляются с IRC по
UUID сообщения (запасной вариант — ник + текст).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .auth import AuthError, TokenManager

log = logging.getLogger("tts_app")

IRC_URL = "wss://irc-ws.chat.twitch.tv:443"
FIRST_MSG_TIMEOUT = 0.7
CACHE_TTL = 120.0
CACHE_MAX_ENTRIES = 2000
_CHANNEL_RE = re.compile(r"^[a-z0-9_]{1,25}$")
_IRC_CONTROL_RE = re.compile(r"[\r\n\x00]")


def _irc_safe(value: str, field: str) -> str:
    """Запретить CR/LF/NUL в подставляемых IRC-полях (защита от инъекции команд)."""
    text = str(value or "")
    if _IRC_CONTROL_RE.search(text):
        raise ValueError(f"IRC: недопустимые управляющие символы в поле {field}")
    return text


# --------------------------------------------------------------------------- IRC parsing


def _unescape_tag(value: str) -> str:
    result: list[str] = []
    index = 0
    mapping = {":": ";", "s": " ", "\\": "\\", "r": "\r", "n": "\n"}
    while index < len(value):
        ch = value[index]
        if ch == "\\" and index + 1 < len(value):
            nxt = value[index + 1]
            result.append(mapping.get(nxt, nxt))
            index += 2
        else:
            result.append(ch)
            index += 1
    return "".join(result)


def parse_tags(raw: str) -> dict[str, str]:
    """Разобрать строку IRCv3-тегов `k=v;k2=v2` (с экранированием)."""
    tags: dict[str, str] = {}
    for item in str(raw or "").split(";"):
        if not item:
            continue
        key, sep, value = item.partition("=")
        key = _unescape_tag(key)
        if not key:
            continue
        tags[key] = _unescape_tag(value) if sep else ""
    return tags


def parse_irc_line(line: str) -> dict[str, Any]:
    """Разобрать одну IRC-строку: @tags :prefix COMMAND params :trailing."""
    rest = str(line or "").strip("\r\n")
    tags: dict[str, str] = {}
    prefix = ""
    if rest.startswith("@"):
        tag_part, _, rest = rest[1:].partition(" ")
        tags = parse_tags(tag_part)
    if rest.startswith(":"):
        prefix, _, rest = rest[1:].partition(" ")
    trailing: str | None = None
    if " :" in rest:
        rest, _, trailing = rest.partition(" :")
    else:
        # Строка может заканчиваться на " :" с пустым trailing.
        stripped = rest.rstrip()
        if stripped.endswith(" :"):
            rest = stripped[:-2]
            trailing = ""
        elif stripped.endswith(":"):
            # Например, «PING :tmi.twitch.tv» уже обработан выше; сюда почти не попадаем.
            pass
    parts = rest.split()
    command = parts[0].upper() if parts else ""
    params = parts[1:]
    result: dict[str, Any] = {
        "tags": tags,
        "prefix": prefix,
        "command": command,
        "params": params,
        "trailing": trailing,
    }
    return result


@dataclass(frozen=True)
class IrcChatMessage:
    message_id: str
    nick: str
    text: str
    first_msg: bool
    channel: str = ""
    sent_ts: float | None = None


def parse_privmsg(line: str, parsed: dict[str, Any] | None = None) -> IrcChatMessage | None:
    """Если строка — PRIVMSG, вернуть сообщение с тегами first-msg/id."""
    data = parsed if parsed is not None else parse_irc_line(line)
    if data.get("command") != "PRIVMSG":
        return None
    params = data.get("params") or []
    channel = str(params[0] if params else "").lstrip("#").lower()
    prefix = str(data.get("prefix") or "")
    nick = prefix.split("!", 1)[0].strip().lower()
    tags = data.get("tags") or {}
    text = str(data.get("trailing") if data.get("trailing") is not None else "")
    sent_ts: float | None = None
    raw_ts = tags.get("tmi-sent-ts")
    if raw_ts:
        try:
            sent_ts = float(raw_ts) / 1000.0
        except (TypeError, ValueError):
            sent_ts = None
    return IrcChatMessage(
        message_id=str(tags.get("id") or "").strip(),
        nick=nick,
        text=text,
        first_msg=str(tags.get("first-msg") or "0").strip() == "1",
        channel=channel,
        sent_ts=sent_ts,
    )


# --------------------------------------------------------------------------- resolver


@dataclass
class _CacheEntry:
    message_id: str
    nick: str
    text: str
    first_msg: bool
    expires_at: float
    keys: list[str] = field(default_factory=list)


def _keys_for(message_id: str, nick: str, text: str) -> list[str]:
    keys: list[str] = []
    clean_id = str(message_id or "").strip().lower()
    if clean_id:
        keys.append(f"id:{clean_id}")
    clean_nick = str(nick or "").strip().lower()
    if clean_nick and text:
        keys.append(f"txt:{clean_nick}\x00{text}")
    return keys


class FirstMsgResolver:
    """Кэш флагов first-msg из IRC и ожидание совпадения для EventSub."""

    def __init__(self, *, ttl: float = CACHE_TTL, max_entries: int = CACHE_MAX_ENTRIES) -> None:
        self.ttl = float(ttl)
        self.max_entries = int(max_entries)
        self.connected = False
        self._entries: OrderedDict[int, _CacheEntry] = OrderedDict()
        self._by_key: dict[str, _CacheEntry] = {}
        self._waiters: dict[str, list[asyncio.Event]] = {}

    def set_connected(self, connected: bool) -> None:
        self.connected = bool(connected)

    def clear(self) -> None:
        for entry in list(self._entries.values()):
            self._remove(entry)
        self._entries.clear()
        self._by_key.clear()

    def _remove(self, entry: _CacheEntry) -> None:
        for key in entry.keys:
            if self._by_key.get(key) is entry:
                self._by_key.pop(key, None)
        self._entries.pop(id(entry), None)

    def _prune(self, now: float) -> None:
        while self._entries:
            first_key = next(iter(self._entries))
            entry = self._entries[first_key]
            if entry.expires_at <= now or len(self._entries) > self.max_entries:
                self._remove(entry)
            else:
                break

    def _notify(self, keys: list[str]) -> None:
        for key in keys:
            for waiter in list(self._waiters.get(key, [])):
                waiter.set()

    def record(self, message: IrcChatMessage) -> None:
        now = time.monotonic()
        self._prune(now)
        keys = _keys_for(message.message_id, message.nick, message.text)
        if not keys:
            return
        for key in keys:
            old = self._by_key.get(key)
            if old is not None:
                self._remove(old)
        entry = _CacheEntry(
            message_id=message.message_id,
            nick=message.nick,
            text=message.text,
            first_msg=bool(message.first_msg),
            expires_at=now + self.ttl,
            keys=keys,
        )
        self._entries[id(entry)] = entry
        for key in keys:
            self._by_key[key] = entry
        self._notify(keys)

    def _take(self, keys: list[str]) -> _CacheEntry | None:
        self._prune(time.monotonic())
        for key in keys:
            entry = self._by_key.get(key)
            if entry is not None:
                self._remove(entry)
                return entry
        return None

    def pending_count(self) -> int:
        self._prune(time.monotonic())
        return len(self._entries)

    @staticmethod
    def _event_keys(event: dict[str, Any]) -> list[str]:
        if not isinstance(event, dict):
            return []
        message = event.get("message") or {}
        text = str(message.get("text") or "") if isinstance(message, dict) else ""
        nick = str(event.get("chatter_user_login") or "")
        message_id = str(event.get("message_id") or "")
        return _keys_for(message_id, nick, text)

    async def resolve_event(self, event: dict[str, Any], timeout: float = FIRST_MSG_TIMEOUT) -> bool:
        """Найти настоящий first-msg для события EventSub.

        Если IRC-сообщение уже пришло — отвечает сразу. Если EventSub пришёл
        раньше IRC — ждёт совпадения до timeout (только пока IRC подключён).
        Нет уверенного совпадения — False (не угадываем).
        """
        keys = self._event_keys(event)
        if not keys:
            return False
        entry = self._take(keys)
        if entry is not None:
            return entry.first_msg
        if timeout <= 0 or not self.connected:
            return False
        waiter = asyncio.Event()
        for key in keys:
            self._waiters.setdefault(key, []).append(waiter)
        try:
            await asyncio.wait_for(waiter.wait(), timeout=float(timeout))
        except asyncio.TimeoutError:
            return False
        finally:
            for key in keys:
                listeners = self._waiters.get(key)
                if listeners and waiter in listeners:
                    listeners.remove(waiter)
                if listeners is not None and not listeners:
                    self._waiters.pop(key, None)
        entry = self._take(keys)
        return bool(entry.first_msg) if entry is not None else False


# --------------------------------------------------------------------------- IRC client


async def _open_ws(url: str, **kwargs: Any):
    """Отдельная обёртка, чтобы тесты могли подменить WebSocket-соединение."""
    from websockets.asyncio.client import connect

    return await connect(url, **kwargs)


class IrcFirstMsgClient:
    """Авторизованное IRC-подключение только на чтение (CAP tags)."""

    def __init__(
        self,
        token_manager: TokenManager,
        channel_login: str,
        resolver: FirstMsgResolver,
        *,
        url: str = IRC_URL,
        connect_fn: Callable[..., Awaitable[Any]] | None = None,
        on_state: Callable[[str, str], None] | None = None,
    ) -> None:
        self.token_manager = token_manager
        channel_login = str(channel_login or "").strip().lstrip("#").lower()
        if channel_login and not _CHANNEL_RE.match(channel_login):
            raise ValueError(
                "IRC: недопустимое имя канала (латиница, цифры и подчёркивание, до 25 символов)"
            )
        self.channel_login = channel_login
        self.resolver = resolver
        self.url = url
        self._connect_fn = connect_fn or _open_ws
        self.on_state = on_state
        self._auth_failures_logged = False
        self._was_connected = False

    def _emit_state(self, state: str, message: str) -> None:
        if self.on_state is None:
            return
        try:
            self.on_state(state, message)
        except Exception:  # noqa: BLE001
            pass

    def _log_once_auth(self, exc: Exception) -> None:
        if not self._auth_failures_logged:
            self._auth_failures_logged = True
            log.warning("[irc] не удалось подключиться к IRC: %s", exc)

    async def run(self) -> None:
        backoff = 1.0
        self._emit_state("connecting", "Подключение к IRC…")
        while True:
            try:
                tokens = await self.token_manager.ensure_valid()
                await self._connect_loop(tokens)
                backoff = 1.0
                self._auth_failures_logged = False
            except asyncio.CancelledError:
                self.resolver.set_connected(False)
                self._was_connected = False
                raise
            except AuthError as exc:
                self.resolver.set_connected(False)
                self._log_once_auth(exc)
                self._was_connected = False
                self._emit_state("unauthorized", f"IRC: {exc}")
                return
            except Exception as exc:  # noqa: BLE001
                self.resolver.set_connected(False)
                log.warning("[irc] соединение потеряно: %s", exc)
                self._emit_state("reconnecting", "IRC: соединение потеряно, переподключаюсь…")
                if self._was_connected:
                    # После реального подключения не копим backoff с прошлых попыток.
                    backoff = 1.0
                self._was_connected = False
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)
            finally:
                self.resolver.set_connected(False)

    async def _connect_loop(self, tokens: dict[str, Any]) -> None:
        access_token = str(tokens.get("access_token") or "").strip()
        login = str(tokens.get("login") or "").strip().lower()
        if not access_token or not login:
            raise AuthError("IRC: в токене нет access_token или login")
        try:
            access_token = _irc_safe(access_token, "access_token")
            login = _irc_safe(login, "login")
        except ValueError as exc:
            raise AuthError(f"IRC: {exc}") from exc
        channel = _irc_safe(self.channel_login, "channel")
        async with await self._connect_fn(
            self.url,
            ping_interval=20,
            ping_timeout=20,
            close_timeout=3,
            max_size=2**20,
            open_timeout=15,
        ) as ws:
            await ws.send("CAP REQ :twitch.tv/tags twitch.tv/commands")
            await ws.send(f"PASS oauth:{access_token}")
            await ws.send(f"NICK {login}")
            await ws.send(f"JOIN #{channel}")
            while True:
                # Liveness обеспечивает WebSocket ping/pong (ping_interval=20):
                # прокси/NAT не считают соединение простаивающим, а мёртвый сокет
                # закрывается по ping_timeout. Свой таймаут на recv() не нужен.
                raw = await ws.recv()
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", errors="replace")
                for line in str(raw).split("\r\n"):
                    if not line:
                        continue
                    await self._handle_line(ws, line, login)

    async def _handle_line(self, ws: Any, line: str, login: str) -> None:
        parsed = parse_irc_line(line)
        command = parsed.get("command") or ""
        params = parsed.get("params") or []
        trailing = parsed.get("trailing")
        if command == "PING":
            reply_target = trailing if trailing is not None else "tmi.twitch.tv"
            try:
                safe_target = _irc_safe(str(reply_target), "PING")
            except ValueError as exc:
                raise ConnectionError(str(exc)) from exc
            await ws.send(f"PONG :{safe_target}")
            return
        if command == "RECONNECT":
            raise ConnectionError("Twitch попросил переподключиться (RECONNECT)")
        if command == "NOTICE":
            text = str(trailing or "")
            lower = text.lower()
            if "authentication failed" in lower or "improperly formatted auth" in lower:
                raise AuthError(
                    "IRC: Twitch не принял токен (нужно право chat:read — переавторизуйтесь в настройках)"
                )
            return
        if command == "JOIN":
            channel = str(params[0] if params else "").lstrip("#").lower()
            prefix = str(parsed.get("prefix") or "")
            nick = prefix.split("!", 1)[0].strip().lower()
            if channel == self.channel_login and (not nick or nick == login):
                self._was_connected = True
                self._auth_failures_logged = False
                if not self.resolver.connected:
                    self.resolver.set_connected(True)
                    log.info("[irc] подключён к #%s (тег first-msg)", self.channel_login)
                    self._emit_state("connected", f"IRC подключён к #{self.channel_login}")
            return
        if command == "PRIVMSG":
            message = parse_privmsg(line, parsed)
            if message is None or message.channel != self.channel_login:
                return
            self.resolver.record(message)
