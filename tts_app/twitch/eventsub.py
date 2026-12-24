"""Клиент Twitch EventSub WebSocket + минимальный Helix.

Официальный push-канал Twitch (тот же механизм, что в Twitch AI Moderator):
- OAuth user token (user:read:chat), автообновление;
- подписка channel.chat.message на сессию;
- keepalive-таймаут, session_reconnect, переподключение с backoff;
- дедупликация уведомлений по metadata.message_id.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from collections import OrderedDict
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from .auth import AuthError, TokenManager

EVENTSUB_URL = "wss://eventsub.wss.twitch.tv/ws"
HELIX_BASE = "https://api.twitch.tv/helix"
MAX_DEDUP = 2000
MAX_RECONNECTS_WITHOUT_WELCOME = 5
REWARD_TITLE_MAX = 45
REWARD_COST_MAX = 1_000_000_000
REWARD_PROMPT_MAX = 200
REWARD_COOLDOWN_MAX = 86_400
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

log = logging.getLogger("tts_app")


class HelixError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def _helix_error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except Exception:
        payload = None
    if isinstance(payload, dict):
        text = ": ".join(
            part
            for part in (
                str(payload.get("error") or "").strip(),
                str(payload.get("message") or "").strip(),
            )
            if part
        )
        if text:
            return text[:400]
    return (response.text or "")[:300]


def build_custom_reward_payload(
    *,
    title: str,
    cost: Any,
    prompt: str = "",
    background_color: str = "#9146ff",
    global_cooldown_seconds: Any = 0,
) -> dict[str, Any]:
    """Проверить поля создания награды и собрать тело запроса Helix."""
    clean_title = str(title or "").strip()
    if not 1 <= len(clean_title) <= REWARD_TITLE_MAX:
        raise ValueError(
            f"Название награды должно быть от 1 до {REWARD_TITLE_MAX} символов."
        )
    if isinstance(cost, bool):
        raise ValueError("Цена награды — целое число от 1 до 1 000 000 000 баллов.")
    try:
        cost_value = int(cost)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "Цена награды — целое число от 1 до 1 000 000 000 баллов."
        ) from exc
    if not 1 <= cost_value <= REWARD_COST_MAX:
        raise ValueError("Цена награды — целое число от 1 до 1 000 000 000 баллов.")
    clean_prompt = str(prompt or "").strip()
    if len(clean_prompt) > REWARD_PROMPT_MAX:
        raise ValueError(f"Подсказка зрителю — не длиннее {REWARD_PROMPT_MAX} символов.")
    color = str(background_color or "#9146ff").strip() or "#9146ff"
    if not _HEX_COLOR_RE.fullmatch(color):
        raise ValueError("Цвет фона должен быть в формате #RRGGBB.")
    if isinstance(global_cooldown_seconds, bool):
        raise ValueError(f"Кулдаун — целое число от 0 до {REWARD_COOLDOWN_MAX} секунд.")
    try:
        cooldown = int(global_cooldown_seconds or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Кулдаун — целое число от 0 до {REWARD_COOLDOWN_MAX} секунд."
        ) from exc
    if not 0 <= cooldown <= REWARD_COOLDOWN_MAX:
        raise ValueError(f"Кулдаун — целое число от 0 до {REWARD_COOLDOWN_MAX} секунд.")
    payload: dict[str, Any] = {
        "title": clean_title,
        "cost": cost_value,
        "background_color": color,
        "is_enabled": True,
        "is_user_input_required": True,
        "should_redemptions_skip_request_queue": False,
        "is_global_cooldown_enabled": cooldown > 0,
    }
    if clean_prompt:
        payload["prompt"] = clean_prompt
    if cooldown > 0:
        payload["global_cooldown_seconds"] = cooldown
    return payload


def _validate_reconnect_url(url: str) -> str:
    """Разрешить переподключение только к WebSocket Twitch по wss://."""
    text = str(url or "").strip()
    try:
        parsed = urlparse(text)
        port = parsed.port
    except ValueError as exc:
        raise ConnectionError("Twitch прислал некорректный адрес переподключения") from exc
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "wss"
        or not (host == "eventsub.wss.twitch.tv" or host.endswith(".wss.twitch.tv"))
        or parsed.username
        or parsed.password
        or port not in (None, 443)
    ):
        raise ConnectionError("Twitch прислал некорректный адрес переподключения")
    return text


async def _open_ws(url: str, **kwargs: Any):
    """Отдельная обёртка, чтобы тесты могли подменить WebSocket-соединение."""
    from websockets.asyncio.client import connect

    return await connect(url, **kwargs)


class TwitchApi:
    def __init__(
        self,
        client_id: str,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.client_id = client_id or ""
        self.timeout = timeout
        self.transport = transport

    def _client(self) -> httpx.AsyncClient:
        if self.transport is not None:
            return httpx.AsyncClient(
                timeout=self.timeout, transport=self.transport, trust_env=False
            )
        return httpx.AsyncClient(timeout=self.timeout)

    def _headers(self, access_token: str) -> dict[str, str]:
        return {
            "Client-Id": self.client_id,
            "Authorization": f"Bearer {access_token}",
        }

    async def get_user_by_login(self, login: str, access_token: str) -> dict[str, Any] | None:
        try:
            async with self._client() as client:
                response = await client.get(
                    f"{HELIX_BASE}/users",
                    params={"login": login},
                    headers=self._headers(access_token),
                )
        except httpx.HTTPError as exc:
            raise HelixError(0, f"Twitch Helix недоступен: {exc}") from exc
        if response.status_code >= 400:
            raise HelixError(
                response.status_code,
                f"Helix users {response.status_code}: {_helix_error_detail(response)}",
            )
        data = response.json().get("data") or []
        return data[0] if data else None

    async def create_eventsub_subscription(
        self,
        access_token: str,
        subscription_type: str,
        version: str,
        condition: dict[str, str],
        session_id: str,
    ) -> dict[str, Any]:
        payload = {
            "type": subscription_type,
            "version": version,
            "condition": condition,
            "transport": {"method": "websocket", "session_id": session_id},
        }
        try:
            async with self._client() as client:
                response = await client.post(
                    f"{HELIX_BASE}/eventsub/subscriptions",
                    json=payload,
                    headers=self._headers(access_token),
                )
        except httpx.HTTPError as exc:
            raise HelixError(0, f"Twitch Helix недоступен: {exc}") from exc
        if response.status_code >= 400:
            raise HelixError(
                response.status_code,
                f"Helix eventsub {response.status_code}: {_helix_error_detail(response)}",
            )
        return response.json()

    async def list_custom_rewards(
        self,
        broadcaster_id: str,
        access_token: str,
        *,
        only_manageable_rewards: bool = False,
    ) -> list[dict[str, Any]]:
        params = {"broadcaster_id": broadcaster_id}
        if only_manageable_rewards:
            params["only_manageable_rewards"] = "true"
        try:
            async with self._client() as client:
                response = await client.get(
                    f"{HELIX_BASE}/channel_points/custom_rewards",
                    params=params,
                    headers=self._headers(access_token),
                )
        except httpx.HTTPError as exc:
            raise HelixError(0, f"Twitch Helix недоступен: {exc}") from exc
        if response.status_code >= 400:
            raise HelixError(
                response.status_code,
                f"Helix custom_rewards {response.status_code}: {_helix_error_detail(response)}",
            )
        try:
            data = response.json().get("data") or []
        except Exception:
            data = []
        return [item for item in data if isinstance(item, dict)]

    async def create_custom_reward(
        self,
        broadcaster_id: str,
        access_token: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            async with self._client() as client:
                response = await client.post(
                    f"{HELIX_BASE}/channel_points/custom_rewards",
                    params={"broadcaster_id": broadcaster_id},
                    json=payload,
                    headers=self._headers(access_token),
                )
        except httpx.HTTPError as exc:
            raise HelixError(0, f"Twitch Helix недоступен: {exc}") from exc
        if response.status_code >= 400:
            raise HelixError(
                response.status_code,
                f"Helix custom_rewards create {response.status_code}: {_helix_error_detail(response)}",
            )
        try:
            data = response.json().get("data") or []
        except Exception:
            data = []
        return data[0] if data and isinstance(data[0], dict) else {}

    async def delete_custom_reward(
        self,
        broadcaster_id: str,
        reward_id: str,
        access_token: str,
    ) -> None:
        try:
            async with self._client() as client:
                response = await client.delete(
                    f"{HELIX_BASE}/channel_points/custom_rewards",
                    params={"broadcaster_id": broadcaster_id, "id": reward_id},
                    headers=self._headers(access_token),
                )
        except httpx.HTTPError as exc:
            raise HelixError(0, f"Twitch Helix недоступен: {exc}") from exc
        if response.status_code >= 400:
            raise HelixError(
                response.status_code,
                f"Helix custom_rewards delete {response.status_code}: {_helix_error_detail(response)}",
            )

    async def update_redemption_status(
        self,
        broadcaster_id: str,
        reward_id: str,
        redemption_id: str,
        status: str,
        access_token: str,
    ) -> dict[str, Any]:
        try:
            async with self._client() as client:
                response = await client.patch(
                    f"{HELIX_BASE}/channel_points/custom_rewards/redemptions",
                    params={
                        "broadcaster_id": broadcaster_id,
                        "reward_id": reward_id,
                        "id": redemption_id,
                    },
                    json={"status": status},
                    headers=self._headers(access_token),
                )
        except httpx.HTTPError as exc:
            raise HelixError(0, f"Twitch Helix недоступен: {exc}") from exc
        if response.status_code >= 400:
            raise HelixError(
                response.status_code,
                "Helix custom_rewards redemption "
                f"{response.status_code}: {_helix_error_detail(response)}",
            )
        try:
            return response.json()
        except Exception:
            return {}


class EventSubClient:
    def __init__(
        self,
        token_manager: TokenManager,
        client_id: str,
        channel_login: str,
        on_chat: Callable[[dict[str, Any]], None],
        on_state: Callable[[str, str], None] | None = None,
        on_broadcaster_id: Callable[[str], None] | None = None,
        channel_points_enabled: bool = False,
        channel_points_reward_id: str = "",
        on_redemption: Callable[[dict[str, Any]], None] | None = None,
    ):
        self.token_manager = token_manager
        self.client_id = client_id or ""
        self.channel_login = str(channel_login or "").strip().lstrip("#").lower()
        self.on_chat = on_chat
        self.on_state = on_state
        self.on_broadcaster_id = on_broadcaster_id
        self.channel_points_enabled = bool(channel_points_enabled)
        self.channel_points_reward_id = str(channel_points_reward_id or "").strip()
        self.on_redemption = on_redemption
        self.api = TwitchApi(self.client_id)
        self.state = "idle"
        self.broadcaster_user_id = ""
        self.channel_points_subscribed = False
        self._seen: OrderedDict[str, bool] = OrderedDict()

    def _set_state(self, state: str, message: str) -> None:
        previous = self.state
        self.state = state
        if state == "connected":
            log.info("[twitch] %s", message)
        elif state == "connecting":
            if previous != "connecting":
                log.info("[twitch] %s", message)
        elif state == "reconnecting":
            if previous != "reconnecting":
                log.warning("[twitch] %s", message)
        elif state == "unauthorized":
            log.warning("[twitch] %s", message)
        elif state == "error":
            log.error("[twitch] %s", message)
        if self.on_state is not None:
            try:
                self.on_state(state, message)
            except Exception:
                pass

    def _is_duplicate(self, event_id: str) -> bool:
        if not event_id:
            return False
        if event_id in self._seen:
            return True
        self._seen[event_id] = True
        while len(self._seen) > MAX_DEDUP:
            self._seen.popitem(last=False)
        return False

    async def run(self) -> None:
        backoff = 1.0
        while True:
            try:
                tokens = await self.token_manager.ensure_valid()
                url = EVENTSUB_URL
                is_reconnect = False
                reconnects_without_welcome = 0
                while True:
                    action, next_url, welcomed = await self._connect_once(
                        url, tokens, is_reconnect=is_reconnect
                    )
                    if action != "reconnect":
                        raise ConnectionError("соединение EventSub закрыто")
                    if welcomed:
                        reconnects_without_welcome = 0
                    else:
                        reconnects_without_welcome += 1
                        if reconnects_without_welcome > MAX_RECONNECTS_WITHOUT_WELCOME:
                            raise ConnectionError(
                                "слишком много переподключений EventSub без приветствия"
                            )
                    # Старый сокет уже закрыт выходом из async with в _connect_once;
                    # следующее подключение идёт итеративно, без вложенной рекурсии.
                    url = _validate_reconnect_url(next_url)
                    is_reconnect = True
                    backoff = 1.0
            except asyncio.CancelledError:
                raise
            except AuthError as exc:
                self._set_state("unauthorized", str(exc))
                raise
            except Exception as exc:  # noqa: BLE001
                self._set_state("reconnecting", f"Соединение с Twitch потеряно: {exc}")
                delay = backoff + random.uniform(0.0, backoff * 0.25)
                await asyncio.sleep(delay)
                backoff = min(backoff * 2.0, 30.0)

    async def _connect_once(self, url: str, tokens: dict[str, Any], *, is_reconnect: bool) -> tuple[str, str, bool]:
        if not is_reconnect and self.state != "reconnecting":
            self._set_state("connecting", f"Подключение к чату #{self.channel_login}…")
        async with await _open_ws(
            url,
            ping_interval=None,
            close_timeout=3,
            max_size=2**22,
            open_timeout=15,
        ) as ws:
            keepalive_timeout = 10.0
            welcomed = False
            while True:
                timeout = (keepalive_timeout + 3.0) if welcomed else 20.0
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
                except asyncio.TimeoutError as exc:
                    raise ConnectionError("Twitch не присылает keepalive") from exc
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", errors="replace")
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                meta = message.get("metadata") or {}
                message_type = meta.get("message_type")
                payload = message.get("payload") or {}

                if message_type == "session_welcome":
                    session = payload.get("session") or {}
                    session_id = session.get("id")
                    try:
                        keepalive_timeout = float(session.get("keepalive_timeout_seconds") or 10)
                    except (TypeError, ValueError):
                        keepalive_timeout = 10.0
                    if not is_reconnect:
                        await self._subscribe(str(session_id or ""), tokens)
                    welcomed = True
                    self._set_state("connected", f"Чат #{self.channel_login} подключён")
                elif message_type == "session_keepalive":
                    continue
                elif message_type == "notification":
                    subscription = payload.get("subscription") or {}
                    sub_type = str(subscription.get("type") or "")
                    if sub_type not in (
                        "channel.chat.message",
                        "channel.channel_points_custom_reward_redemption.add",
                    ):
                        continue
                    event_id = str(meta.get("message_id") or "")
                    if self._is_duplicate(event_id):
                        continue
                    event = payload.get("event") or {}
                    if sub_type == "channel.chat.message":
                        # Награда с текстом приходит и как обычное chat message
                        # с channel_points_custom_reward_id. Не передаём этот
                        # дубль в чат — его обработает только on_redemption.
                        chat_reward_id = str(
                            event.get("channel_points_custom_reward_id") or ""
                        ).strip()
                        if (
                            chat_reward_id
                            and self.channel_points_reward_id
                            and chat_reward_id == self.channel_points_reward_id
                        ):
                            continue
                        try:
                            self.on_chat(event)
                        except Exception as exc:  # noqa: BLE001
                            log.exception("[twitch] ошибка обработки сообщения: %s", exc)
                        continue
                    if not self.channel_points_enabled or self.on_redemption is None:
                        continue
                    reward = event.get("reward") or {}
                    if (
                        self.channel_points_reward_id
                        and str(reward.get("id") or "") != self.channel_points_reward_id
                    ):
                        continue
                    status = str(event.get("status") or "").strip().lower()
                    if status and status != "unfulfilled":
                        continue
                    try:
                        self.on_redemption(event)
                    except Exception as exc:  # noqa: BLE001
                        log.exception("[twitch] ошибка обработки награды Channel Points: %s", exc)
                elif message_type == "session_reconnect":
                    session = payload.get("session") or {}
                    reconnect_url = str(session.get("reconnect_url") or "").strip()
                    if not reconnect_url:
                        raise ConnectionError("Twitch не прислал адрес переподключения")
                    self._set_state("reconnecting", "Twitch переподключает сессию…")
                    return "reconnect", reconnect_url, welcomed
                elif message_type == "revocation":
                    subscription = payload.get("subscription") or {}
                    sub_type = str(subscription.get("type") or "")
                    if sub_type == "channel.channel_points_custom_reward_redemption.add":
                        self.channel_points_subscribed = False
                        log.warning(
                            "[twitch] подписка на награды Channel Points отозвана Twitch (%s)",
                            subscription.get("status") or "revoked",
                        )
                        continue
                    raise AuthError(
                        "подписка отозвана Twitch: "
                        f"{subscription.get('type')} ({subscription.get('status')}) — "
                        "войдите с Twitch заново."
                    )

    async def _subscribe(self, session_id: str, tokens: dict[str, Any]) -> None:
        if not session_id:
            raise RuntimeError("EventSub не прислал session_id")
        self.channel_points_subscribed = False
        access_token = tokens["access_token"]
        try:
            channel = await self.api.get_user_by_login(self.channel_login, access_token)
        except HelixError as exc:
            if exc.status_code == 401:
                tokens = await self.token_manager.force_refresh()
                access_token = tokens["access_token"]
                channel = await self.api.get_user_by_login(self.channel_login, access_token)
            else:
                raise
        if not channel:
            raise RuntimeError(f"канал Twitch не найден: {self.channel_login}")
        self.broadcaster_user_id = str(channel["id"])
        if self.on_broadcaster_id is not None:
            try:
                self.on_broadcaster_id(self.broadcaster_user_id)
            except Exception:  # noqa: BLE001
                pass
        condition = {
            "broadcaster_user_id": self.broadcaster_user_id,
            "user_id": str(tokens.get("user_id") or ""),
        }
        try:
            await self.api.create_eventsub_subscription(
                access_token,
                "channel.chat.message",
                "1",
                condition,
                session_id,
            )
        except HelixError as exc:
            if exc.status_code == 401:
                tokens = await self.token_manager.force_refresh()
                await self.api.create_eventsub_subscription(
                    tokens["access_token"],
                    "channel.chat.message",
                    "1",
                    condition,
                    session_id,
                )
            elif exc.status_code == 409:
                log.info("[twitch] подписка channel.chat.message уже существует для сессии")
            else:
                raise RuntimeError(f"не удалось подписаться на чат: {exc}") from exc
        log.info(
            "[twitch] подписка channel.chat.message создана (канал %s, id %s)",
            self.channel_login,
            self.broadcaster_user_id,
        )
        await self._subscribe_channel_points(session_id, tokens)

    async def _create_channel_points_subscription(
        self,
        access_token: str,
        condition: dict[str, str],
        session_id: str,
    ) -> None:
        try:
            await self.api.create_eventsub_subscription(
                access_token,
                "channel.channel_points_custom_reward_redemption.add",
                "1",
                condition,
                session_id,
            )
        except HelixError as exc:
            if exc.status_code == 409:
                log.info(
                    "[twitch] подписка на награды Channel Points уже существует для сессии"
                )
                return
            raise

    async def _subscribe_channel_points(
        self,
        session_id: str,
        tokens: dict[str, Any],
    ) -> None:
        if not self.channel_points_enabled:
            return
        reward_id = str(self.channel_points_reward_id or "").strip()
        if not reward_id:
            log.info(
                "[twitch] награды Channel Points включены, но награда не выбрана — подписка не создана"
            )
            return
        scopes = {str(scope) for scope in (tokens.get("scopes") or [])}
        if "channel:read:redemptions" not in scopes:
            log.warning(
                "[twitch] для наград Channel Points не хватает права channel:read:redemptions — "
                "подтвердите доступ в панели"
            )
            return
        token_user_id = str(tokens.get("user_id") or "").strip()
        if token_user_id and token_user_id != self.broadcaster_user_id:
            log.warning(
                "[twitch] награды Channel Points доступны только под аккаунтом канала #%s — "
                "подписка не создана (вход выполнен под другим аккаунтом)",
                self.channel_login,
            )
            return
        condition = {
            "broadcaster_user_id": self.broadcaster_user_id,
            "reward_id": reward_id,
        }
        try:
            await self._create_channel_points_subscription(
                str(tokens.get("access_token") or ""),
                condition,
                session_id,
            )
        except HelixError as exc:
            if exc.status_code == 401:
                try:
                    refreshed = await self.token_manager.force_refresh()
                    await self._create_channel_points_subscription(
                        str(refreshed.get("access_token") or ""),
                        condition,
                        session_id,
                    )
                except Exception as exc2:  # noqa: BLE001
                    log.warning(
                        "[twitch] не удалось подписаться на награды Channel Points после обновления токена: %s",
                        exc2,
                    )
                    return
            else:
                log.warning(
                    "[twitch] не удалось подписаться на награды Channel Points (%s): %s",
                    exc.status_code,
                    exc,
                )
                return
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "[twitch] не удалось подписаться на награды Channel Points: %s",
                exc,
            )
            return
        self.channel_points_subscribed = True
        log.info(
            "[twitch] подписка на награды Channel Points создана (reward %s)",
            reward_id,
        )
