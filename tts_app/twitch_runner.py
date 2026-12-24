"""Twitch runtime: EventSub/IRC, очередь чата, OAuth и фоновое продление токена."""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any, Awaitable, Callable, Iterable

from .config import DEFAULT_TWITCH_CLIENT_ID, Config, ConfigStore
from .pipeline import SKIP_REASON_BOT_STOPPED, SKIP_REASON_EMERGENCY_STOP
from .twitch.auth import (
    DEVICE_IDLE_STATUS,
    AuthError,
    DeviceCodeFlow,
    NetworkError,
    TokenManager,
    TokenStore,
    normalize_scope_groups,
    requested_scopes,
)
from .twitch.eventsub import EventSubClient, HelixError, TwitchApi, build_custom_reward_payload
from .twitch.irc_first_msg import FIRST_MSG_TIMEOUT, FirstMsgResolver, IrcFirstMsgClient

MAX_CHAT_QUEUE = 1000
# Публичный refresh-токен Twitch живёт 30 дней, но каждый refresh выдаёт новый
# токен с новым сроком. Фоновое продление раз в 6 часов не даёт сессии истечь,
# пока приложение запущено (в том числе в трее).
REFRESH_KEEPALIVE_INTERVAL = 6 * 3600.0
REFRESH_KEEPALIVE_AGE = 12 * 3600.0


def _public_custom_reward(item: dict[str, Any], is_manageable: bool) -> dict[str, Any]:
    return {
        "id": str(item.get("id") or ""),
        "title": str(item.get("title") or ""),
        "cost": int(item.get("cost") or 0),
        "prompt": str(item.get("prompt") or ""),
        "is_user_input_required": bool(item.get("is_user_input_required")),
        "is_enabled": bool(item.get("is_enabled", True)),
        "is_paused": bool(item.get("is_paused", False)),
        "should_redemptions_skip_request_queue": bool(
            item.get("should_redemptions_skip_request_queue", False)
        ),
        "is_manageable": bool(is_manageable),
    }


class TwitchRunner:
    """Жизненный цикл подключения к Twitch, чат-очередь и авторизация."""

    def __init__(
        self,
        *,
        store: ConfigStore,
        token_store: TokenStore,
        log: Any,
        stats: dict[str, Any],
        auth_transport: Any = None,
        bind_loop: Callable[[asyncio.AbstractEventLoop], None],
        publish_status: Callable[[], None],
        publish_auth: Callable[[], None],
        handle_chat_event: Callable[..., None],
        skip: Callable[..., None],
        reset_chat_guards: Callable[[], None],
        start_workers: Callable[[], None],
        start_bot_callback: Callable[[], Awaitable[None]],
        stop_bot_callback: Callable[[], Awaitable[None]],
        irc_client_factory: Callable[..., Any] | None = None,
        on_broadcaster_id: Callable[[str], None] | None = None,
        handle_redemption_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.store = store
        self.token_store = token_store
        self.log = log
        self.stats = stats
        self._auth_transport = auth_transport
        self._bind_loop = bind_loop
        self._publish_status = publish_status
        self._publish_auth = publish_auth
        self._handle_chat_event = handle_chat_event
        self._skip = skip
        self._reset_chat_guards = reset_chat_guards
        self._start_workers = start_workers
        self._start_bot_callback = start_bot_callback
        self._stop_bot_callback = stop_bot_callback
        self._irc_client_factory = irc_client_factory or IrcFirstMsgClient
        self._on_broadcaster_id = on_broadcaster_id
        self._handle_redemption_event = handle_redemption_event

        self._loop: asyncio.AbstractEventLoop | None = None
        self._twitch_task: asyncio.Task | None = None
        self._twitch_client: EventSubClient | None = None
        self._manageable_reward_ids: set[str] | None = None
        self._oauth_flow: DeviceCodeFlow | None = None
        self._token_keepalive_task: asyncio.Task | None = None
        self._auth_lock: asyncio.Lock | None = None
        self._auth_lock_loop: asyncio.AbstractEventLoop | None = None
        self.first_msg_resolver = FirstMsgResolver()
        self._chat_queue: asyncio.Queue | None = None
        self._chat_consumer_task: asyncio.Task | None = None
        self._irc_task: asyncio.Task | None = None

        self.bot_state = "stopped"
        self.bot_message = "Бот остановлен"
        self._eventsub_state = "stopped"
        self._eventsub_message = ""
        self._irc_state = "stopped"
        self._irc_message = ""
        self.defer_autostart_for_updates = False
        self._autostart_waiting_for_update = False

    # ------------------------------------------------------------------ token keepalive / auth lock

    def _auth_serial_lock(self) -> asyncio.Lock:
        """Общий lock токенов для бота, фонового продления и logout в текущем loop."""
        loop = asyncio.get_running_loop()
        if self._auth_lock is None or self._auth_lock_loop is not loop:
            self._auth_lock = asyncio.Lock()
            self._auth_lock_loop = loop
        return self._auth_lock

    def start_token_keepalive(self) -> None:
        if self._token_keepalive_task is None or self._token_keepalive_task.done():
            self._token_keepalive_task = asyncio.create_task(
                self._token_keepalive_loop(), name="token-keepalive"
            )

    async def stop_token_keepalive(self) -> None:
        task, self._token_keepalive_task = self._token_keepalive_task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                self.log.warning("[oauth] ошибка фонового продления токена: %s", exc)

    async def _token_keepalive_loop(self) -> None:
        while True:
            try:
                await self.refresh_token_if_due()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.log.warning(
                    "[oauth] ошибка фонового продления входа: %s", exc.__class__.__name__
                )
            await asyncio.sleep(REFRESH_KEEPALIVE_INTERVAL)

    # ------------------------------------------------------------------ autostart

    async def auto_start(self) -> None:
        cfg = self.store.get()
        try:
            delay = float(os.environ.get("TTS_STARTUP_DELAY", "0") or 0)
        except ValueError:
            delay = 0.0
        if delay > 0:
            self.log.info("[бот] автозапуск: подключаюсь к Twitch через %.0f с", delay)
            await asyncio.sleep(delay)
        if not cfg.auto_start:
            self._set_bot_state("stopped", "Бот остановлен (автозапуск бота выключен)")
            return
        if self.defer_autostart_for_updates and cfg.updates.auto_check:
            self._autostart_waiting_for_update = True
            self.defer_autostart_for_updates = False
            self.log.info("[бот] автозапуск отложен до завершения проверки обновлений")
            self._set_bot_state("stopped", "Проверка обновлений…")
            return
        if not cfg.channel:
            self._set_bot_state("stopped", "Укажите канал в настройках")
            return
        if not cfg.twitch_client_id:
            self._set_bot_state("unauthorized", "Не задан Client ID приложения Twitch")
            return
        if not self.token_store.info(cfg.twitch_client_id)["authorized"]:
            self._set_bot_state("unauthorized", "Нет авторизации Twitch — нажмите «Войти с Twitch»")
            return
        try:
            await self._start_bot_callback()
        except Exception as exc:  # noqa: BLE001
            self.log.warning("[бот] автозапуск не удался: %s", exc)

    def release_deferred_autostart(self, reason: str) -> None:
        if not self._autostart_waiting_for_update:
            return
        self._autostart_waiting_for_update = False
        self.defer_autostart_for_updates = False
        self.log.info("[бот] проверка обновлений завершена (%s) — запускаю автозапуск", reason)
        loop = self._loop
        if loop is not None and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(self._resume_autostart(), loop)

            def _done(done_future: Any) -> None:
                try:
                    done_future.result()
                except Exception as exc:  # noqa: BLE001
                    self.log.warning(
                        "[бот] автозапуск после проверки обновлений не удался: %s", exc
                    )

            future.add_done_callback(_done)
        else:
            self._resume_autostart_threadsafe()

    def _resume_autostart_threadsafe(self) -> None:
        try:
            asyncio.run(self._resume_autostart())
        except Exception as exc:  # noqa: BLE001
            self.log.warning("[бот] автозапуск после проверки обновлений не удался: %s", exc)

    async def _resume_autostart(self) -> None:
        if self._bot_running():
            return
        await self.auto_start()

    # ------------------------------------------------------------------ bot state / lifecycle

    def _set_bot_state(self, state: str, message: str) -> None:
        self.bot_state = state
        self.bot_message = message
        self._publish_status()

    def _bot_running(self) -> bool:
        return bool(self._twitch_task and not self._twitch_task.done())

    async def start_bot(self) -> None:
        if self._bot_running():
            return
        self._autostart_waiting_for_update = False
        self.defer_autostart_for_updates = False
        cfg = self.store.get()
        if not cfg.channel:
            self._set_bot_state("stopped", "Укажите канал в настройках")
            raise ValueError("Не указан канал Twitch")
        if not cfg.twitch_client_id:
            self._set_bot_state("unauthorized", "Не задан Client ID приложения Twitch")
            raise ValueError("Не задан Client ID приложения Twitch")
        tokens_info = self.token_store.info(cfg.twitch_client_id)
        if not tokens_info["authorized"]:
            self._set_bot_state("unauthorized", "Нет авторизации Twitch — нажмите «Войти с Twitch»")
            if tokens_info["client_mismatch"] or tokens_info["client_missing"]:
                raise ValueError(
                    "Сохранённый токен Twitch относится к другому приложению — войдите с Twitch заново"
                )
            raise ValueError("Нет авторизации Twitch")
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
            self._bind_loop(self._loop)
        self._reset_chat_guards()
        self._start_workers()
        self.log.info("[бот] запуск для канала #%s", cfg.channel)
        self._eventsub_state = "connecting"
        self._eventsub_message = "Подключение к Twitch…"
        self._irc_state = "connecting"
        self._irc_message = "Подключение к IRC…"
        self._set_bot_state("connecting", "Подключение к Twitch…")
        self._chat_queue = asyncio.Queue(maxsize=MAX_CHAT_QUEUE)
        self._chat_consumer_task = asyncio.create_task(
            self._chat_consumer_loop(self._chat_queue), name="chat-consumer"
        )
        self._twitch_task = asyncio.create_task(self._run_twitch(cfg), name="twitch-eventsub")

    async def _run_twitch(self, cfg: Config) -> None:
        token_manager = TokenManager(
            self.token_store,
            cfg.twitch_client_id,
            cfg.twitch_client_secret,
            transport=self._auth_transport,
            lock=self._auth_serial_lock(),
        )
        client = EventSubClient(
            token_manager,
            cfg.twitch_client_id,
            cfg.channel,
            self._on_twitch_chat_event,
            on_state=self._on_twitch_state,
            on_broadcaster_id=self._on_broadcaster_id,
            channel_points_enabled=bool(cfg.channel_points.enabled),
            channel_points_reward_id=cfg.channel_points.reward_id,
            on_redemption=self._on_twitch_redemption_event,
        )
        self._twitch_client = client
        irc_task = asyncio.create_task(
            self._run_irc(token_manager, cfg.channel), name="twitch-irc"
        )
        self._irc_task = irc_task
        try:
            await client.run()
        except asyncio.CancelledError:
            self._set_bot_state("stopped", "Бот остановлен")
            raise
        except AuthError as exc:
            self.log.warning("[twitch] %s", exc)
            self._set_bot_state("unauthorized", str(exc))
        except Exception as exc:  # noqa: BLE001
            self.log.error("[twitch] клиент остановлен с ошибкой: %s", exc)
            self._set_bot_state("error", str(exc))
        finally:
            if self._twitch_client is client:
                self._twitch_client = None
            self._irc_task = None
            if not irc_task.done():
                irc_task.cancel()
            try:
                await irc_task
            except (asyncio.CancelledError, Exception):
                pass
            self.first_msg_resolver.set_connected(False)

    async def _run_irc(self, token_manager: TokenManager, channel: str) -> None:
        try:
            client = self._irc_client_factory(
                token_manager,
                channel,
                self.first_msg_resolver,
                on_state=self._on_irc_state,
            )
            await client.run()
        except asyncio.CancelledError:
            raise
        except (AuthError, ValueError) as exc:
            self.log.warning("[irc] %s", exc)
            self._on_irc_state("unauthorized", f"IRC: {exc}")
        finally:
            self.first_msg_resolver.set_connected(False)

    def _on_twitch_chat_event(self, event: dict[str, Any]) -> None:
        queue_obj = self._chat_queue
        if queue_obj is None:
            self._handle_chat_event(event)
            return
        item = (time.time(), event)
        try:
            queue_obj.put_nowait(item)
        except asyncio.QueueFull:
            # Защита памяти: отбрасываем самое старое событие, а не копим бесконечно.
            try:
                queue_obj.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                queue_obj.put_nowait(item)
            except asyncio.QueueFull:
                pass
            self.log.warning("[twitch] очередь событий переполнена — старейшее сообщение отброшено")
        except Exception as exc:  # noqa: BLE001
            self.log.warning("[twitch] не удалось поставить сообщение в очередь: %s", exc)

    def _on_twitch_redemption_event(self, event: dict[str, Any]) -> None:
        callback = self._handle_redemption_event
        if callback is None:
            return
        try:
            callback(event)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("[баллы] ошибка обработки награды: %s", exc)

    async def _chat_consumer_loop(self, chat_queue: asyncio.Queue) -> None:
        while True:
            received_at, event = await chat_queue.get()
            try:
                first_msg = await self.first_msg_resolver.resolve_event(event, FIRST_MSG_TIMEOUT)
                self._handle_chat_event(event, first_msg=first_msg, received_at=received_at)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.log.exception("[twitch] ошибка обработки сообщения: %s", exc)

    def _apply_component_state(self, source: str, state: str, message: str) -> None:
        if source == "eventsub":
            previous, self._eventsub_state, self._eventsub_message = (
                self._eventsub_state,
                state,
                message,
            )
        else:
            previous, self._irc_state, self._irc_message = (
                self._irc_state,
                state,
                message,
            )
        failure_states = ("reconnecting", "error", "unauthorized")
        if state in failure_states and previous not in failure_states:
            # Считаем один сбой на эпизод, а не каждую попытку переподключения.
            self.stats["errors"] += 1
        self._recompute_bot_state()

    def _on_twitch_state(self, state: str, message: str) -> None:
        self._apply_component_state("eventsub", state, message)

    def _on_irc_state(self, state: str, message: str) -> None:
        self._apply_component_state("irc", state, message)

    def _recompute_bot_state(self) -> None:
        if not self._bot_running():
            return
        es_state = self._eventsub_state
        if es_state in ("connecting", "reconnecting", "unauthorized", "error"):
            self._set_bot_state(
                es_state, self._eventsub_message or "Подключение к Twitch…"
            )
            return
        if es_state == "connected":
            irc_state = self._irc_state
            if irc_state in ("connecting", "reconnecting", "unauthorized", "error"):
                # Основной канал EventSub работает, но IRC для first-msg ещё не готов.
                self._set_bot_state(
                    "reconnecting", self._irc_message or "IRC: переподключение…"
                )
            else:
                self._set_bot_state(
                    "connected", self._eventsub_message or "Чат подключён"
                )
            return
        self._set_bot_state(es_state or "connecting", self._eventsub_message)

    async def _stop_twitch_task(self) -> None:
        tasks = [
            task
            for task in (self._twitch_task, self._irc_task, self._chat_consumer_task)
            if task is not None
        ]
        self._twitch_task = None
        self._twitch_client = None
        self._irc_task = None
        self._chat_consumer_task = None
        for task in tasks:
            if not task.done():
                task.cancel()
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self.first_msg_resolver.set_connected(False)
        self.first_msg_resolver.clear()
        queue_obj, self._chat_queue = self._chat_queue, None
        if queue_obj is not None:
            while not queue_obj.empty():
                try:
                    queue_obj.get_nowait()
                except Exception:
                    break

    async def stop_bot(self) -> None:
        was_running = self._bot_running() or self.bot_state not in ("stopped",)
        await self._stop_twitch_task()
        self._skip(announce=False, reason=SKIP_REASON_BOT_STOPPED)
        self._reset_chat_guards()
        self._eventsub_state = "stopped"
        self._eventsub_message = ""
        self._irc_state = "stopped"
        self._irc_message = ""
        if was_running:
            self.log.info("[бот] остановлен")
        self._set_bot_state("stopped", "Бот остановлен")

    # ------------------------------------------------------------------ OAuth / auth

    def auth_status(self) -> dict[str, Any]:
        cfg = self.store.get()
        tokens = self.token_store.info(cfg.twitch_client_id)
        mode = "confidential" if cfg.twitch_client_secret else "public"
        flow = (
            self._oauth_flow.status_dict()
            if self._oauth_flow is not None
            else dict(DEVICE_IDLE_STATUS, mode=mode)
        )
        return {
            "tokens": tokens,
            "flow": flow,
            "client_id": cfg.twitch_client_id,
            "default_client_id": DEFAULT_TWITCH_CLIENT_ID,
            "client_mode": mode,
            "client_configured": bool(cfg.twitch_client_id),
        }

    async def refresh_token_if_due(self) -> bool:
        """Фоново продлить вход, если refresh-токен давно не обновлялся.

        Работает и при выключенном боте: приложение в трее остаётся запущенным
        и раз в несколько часов обновляет refresh-токен публичного клиента,
        сбрасывая его 30-дневный срок.
        """
        cfg = self.store.get()
        if not cfg.twitch_client_id:
            return False
        flow = self._oauth_flow
        if flow is not None and flow.status.get("state") == "waiting":
            return False
        if not self.token_store.info(cfg.twitch_client_id)["authorized"]:
            return False
        # lock передаётся в TokenManager: он же сериализует refresh бота,
        # фоновое продление и logout/смену приложения.
        manager = TokenManager(
            self.token_store,
            cfg.twitch_client_id,
            cfg.twitch_client_secret,
            transport=self._auth_transport,
            lock=self._auth_serial_lock(),
        )
        try:
            updated = await manager.keepalive_if_due(REFRESH_KEEPALIVE_AGE)
        except AuthError as exc:
            self.log.warning("[oauth] не удалось продлить вход: %s", exc)
            self._publish_auth()
            return False
        except NetworkError as exc:
            self.log.warning("[oauth] не удалось продлить вход (сеть): %s", exc)
            return False
        except Exception as exc:  # noqa: BLE001
            self.log.warning("[oauth] ошибка продления входа: %s", exc.__class__.__name__)
            return False
        if updated is None:
            return False
        self.log.info("[oauth] сессия Twitch продлена в фоне")
        self._publish_auth()
        return True

    async def start_auth(self, groups: Iterable[str] | None = None) -> dict[str, Any]:
        cfg = self.store.get()
        if not cfg.twitch_client_id:
            raise ValueError("Не задан Client ID приложения Twitch в настройках.")
        if groups is None:
            requested_groups = ["channel_points"] if cfg.channel_points.enabled else []
        else:
            requested_groups = normalize_scope_groups(groups)
        scopes = requested_scopes(requested_groups)
        current = self._oauth_flow
        if (
            current is not None
            and current.status.get("state") == "waiting"
            and current.client_id == cfg.twitch_client_id
            and current.client_secret == cfg.twitch_client_secret
            and list(getattr(current, "scopes", [])) == scopes
        ):
            return current.status_dict()
        await self._cancel_oauth()
        flow = DeviceCodeFlow(
            self.token_store,
            cfg.twitch_client_id,
            cfg.twitch_client_secret,
            on_finished=self._on_oauth_finished,
            transport=self._auth_transport,
            groups=requested_groups,
        )
        self._oauth_flow = flow
        try:
            status = await flow.start()
        except Exception:
            if self._oauth_flow is flow:
                self._oauth_flow = None
            raise
        self.log.info(
            "[oauth] запрошен код устройства (%s%s)",
            "конфиденциальный клиент" if cfg.twitch_client_secret else "публичный клиент",
            f", группы: {', '.join(requested_groups)}" if requested_groups else "",
        )
        self._publish_auth()
        return status

    async def cancel_auth(self) -> dict[str, Any]:
        await self._cancel_oauth()
        self.log.info("[oauth] ожидание входа отменено")
        self._publish_auth()
        return self.auth_status()

    async def _cancel_oauth(self) -> None:
        flow, self._oauth_flow = self._oauth_flow, None
        if flow is not None:
            try:
                await flow.stop()
            except Exception as exc:  # noqa: BLE001
                self.log.warning("[oauth] не удалось остановить ожидание входа: %s", exc)

    async def _on_oauth_finished(self, status: dict[str, Any]) -> None:
        state = status.get("state")
        if state == "done":
            self.log.info("[oauth] авторизация пройдена: %s", status.get("login") or "")
            self.invalidate_reward_cache()
        elif state == "failed":
            self.log.warning("[oauth] авторизация не завершена: %s", status.get("message") or "")
        self._publish_auth()
        if state == "done":
            cfg = self.store.get()
            if self._bot_running():
                await self._stop_bot_callback()
                try:
                    await self._start_bot_callback()
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("[бот] не удалось перезапустить после авторизации: %s", exc)
            elif cfg.channel and cfg.auto_start:
                try:
                    await self._start_bot_callback()
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("[бот] не удалось запустить после авторизации: %s", exc)

    async def logout(self) -> None:
        await self._cancel_oauth()
        await self._stop_twitch_task()
        async with self._auth_serial_lock():
            # Ждём возможный фоновый refresh, чтобы он не вернул токены после очистки.
            self.token_store.clear()
        self.log.info("[oauth] авторизация сброшена")
        self._set_bot_state("unauthorized", "Нет авторизации Twitch — нажмите «Войти с Twitch»")
        self._publish_auth()

    async def list_custom_rewards(self) -> list[dict[str, Any]]:
        """Получить кастомные награды канала через Helix и отметить управляемые."""
        cfg = self.store.get()
        if not cfg.channel:
            raise ValueError("Не указан канал Twitch — сохраните канал в настройках.")
        scopes = self._require_channel_points_access("read")
        has_manage = "channel:manage:redemptions" in scopes
        manager = TokenManager(
            self.token_store,
            cfg.twitch_client_id,
            cfg.twitch_client_secret,
            transport=self._auth_transport,
            lock=self._auth_serial_lock(),
        )
        api = TwitchApi(cfg.twitch_client_id)
        tokens = await manager.ensure_valid()
        access_token = str(tokens.get("access_token") or "")

        async def fetch_lists(
            token: str,
            broadcaster_id: str,
        ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
            general = await api.list_custom_rewards(broadcaster_id, token)
            try:
                manageable = await api.list_custom_rewards(
                    broadcaster_id, token, only_manageable_rewards=True
                )
            except HelixError as exc:
                if exc.status_code == 403 and not has_manage:
                    manageable = []
                else:
                    raise
            return general, manageable

        try:
            broadcaster_id = await self._resolve_broadcaster_id(api, cfg.channel, access_token)
            self._ensure_channel_owner(cfg, tokens, broadcaster_id)
            general, manageable = await fetch_lists(access_token, broadcaster_id)
        except HelixError as exc:
            if exc.status_code == 401 and self._is_broadcaster_mismatch_text(str(exc)):
                raise self._channel_owner_mismatch_error(cfg) from exc
            if exc.status_code != 401:
                raise
            tokens = await manager.force_refresh()
            access_token = str(tokens.get("access_token") or "")
            broadcaster_id = await self._resolve_broadcaster_id(api, cfg.channel, access_token)
            self._ensure_channel_owner(cfg, tokens, broadcaster_id)
            general, manageable = await fetch_lists(access_token, broadcaster_id)
        manageable_ids = {
            str(item.get("id") or "") for item in manageable if item.get("id")
        }
        self._manageable_reward_ids = set(manageable_ids)
        return [
            _public_custom_reward(item, str(item.get("id") or "") in manageable_ids)
            for item in general
        ]

    async def create_custom_reward(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Создать награду от Client-Id приложения с обязательным вводом текста."""
        self._require_channel_points_access("manage")
        normalized = build_custom_reward_payload(
            title=payload.get("title", ""),
            cost=payload.get("cost"),
            prompt=payload.get("prompt", ""),
            background_color=payload.get("background_color", "#9146ff"),
            global_cooldown_seconds=payload.get("global_cooldown_seconds", 0),
        )
        cfg = self.store.get()
        if not cfg.channel:
            raise ValueError("Не указан канал Twitch — сохраните канал в настройках.")
        manager = TokenManager(
            self.token_store,
            cfg.twitch_client_id,
            cfg.twitch_client_secret,
            transport=self._auth_transport,
            lock=self._auth_serial_lock(),
        )
        api = TwitchApi(cfg.twitch_client_id)
        tokens = await manager.ensure_valid()
        access_token = str(tokens.get("access_token") or "")

        async def create(token: str, token_data: dict[str, Any]) -> dict[str, Any]:
            broadcaster_id = await self._resolve_broadcaster_id(api, cfg.channel, token)
            self._ensure_channel_owner(cfg, token_data, broadcaster_id)
            return await api.create_custom_reward(broadcaster_id, token, normalized)

        try:
            created = await create(access_token, tokens)
        except HelixError as exc:
            if exc.status_code == 401 and self._is_broadcaster_mismatch_text(str(exc)):
                raise self._channel_owner_mismatch_error(cfg) from exc
            if exc.status_code != 401:
                raise
            tokens = await manager.force_refresh()
            access_token = str(tokens.get("access_token") or "")
            created = await create(access_token, tokens)
        reward_id = str(created.get("id") or "")
        if not reward_id:
            raise HelixError(502, "Twitch не вернул данные созданной награды")
        if self._manageable_reward_ids is not None:
            self._manageable_reward_ids.add(reward_id)
        reward = _public_custom_reward(created, True)
        reward["is_user_input_required"] = True
        reward["should_redemptions_skip_request_queue"] = False
        return reward

    async def delete_custom_reward(self, reward_id: str) -> None:
        """Удалить награду, созданную нашим Client-Id."""
        self._require_channel_points_access("manage")
        target = str(reward_id or "").strip()
        if not target:
            raise ValueError("Не указан ID награды.")
        cfg = self.store.get()
        if not cfg.channel:
            raise ValueError("Не указан канал Twitch — сохраните канал в настройках.")
        manager = TokenManager(
            self.token_store,
            cfg.twitch_client_id,
            cfg.twitch_client_secret,
            transport=self._auth_transport,
            lock=self._auth_serial_lock(),
        )
        api = TwitchApi(cfg.twitch_client_id)
        tokens = await manager.ensure_valid()
        access_token = str(tokens.get("access_token") or "")

        async def delete(token: str, token_data: dict[str, Any]) -> None:
            broadcaster_id = await self._resolve_broadcaster_id(api, cfg.channel, token)
            self._ensure_channel_owner(cfg, token_data, broadcaster_id)
            await api.delete_custom_reward(broadcaster_id, target, token)

        try:
            await delete(access_token, tokens)
        except HelixError as exc:
            if exc.status_code == 401 and self._is_broadcaster_mismatch_text(str(exc)):
                raise self._channel_owner_mismatch_error(cfg) from exc
            if exc.status_code != 401:
                raise
            tokens = await manager.force_refresh()
            access_token = str(tokens.get("access_token") or "")
            await delete(access_token, tokens)
        if self._manageable_reward_ids is not None:
            self._manageable_reward_ids.discard(target)

    async def update_redemption_status(
        self,
        redemption_id: str,
        reward_id: str,
        status: str,
    ) -> bool:
        """Обновить статус заявки (FULFILLED/CANCELED), если это разрешено и безопасно."""
        if status not in ("FULFILLED", "CANCELED"):
            return False
        target_redemption = str(redemption_id or "").strip()
        target_reward = str(reward_id or "").strip()
        if not target_redemption or not target_reward:
            return False
        cfg = self.store.get()
        if not cfg.channel_points.enabled or cfg.channel_points.reward_id != target_reward:
            return False
        scopes = self._token_scopes(cfg)
        if "channel:manage:redemptions" not in scopes:
            return False
        if self._manageable_reward_ids is None:
            try:
                await self.list_custom_rewards()
            except Exception as exc:  # noqa: BLE001
                self.log.warning(
                    "[баллы] не удалось проверить управляемость награды %s: %s",
                    target_reward,
                    exc,
                )
                return False
        if target_reward not in (self._manageable_reward_ids or set()):
            return False
        try:
            manager = TokenManager(
                self.token_store,
                cfg.twitch_client_id,
                cfg.twitch_client_secret,
                transport=self._auth_transport,
                lock=self._auth_serial_lock(),
            )
            api = TwitchApi(cfg.twitch_client_id)
            tokens = await manager.ensure_valid()
            access_token = str(tokens.get("access_token") or "")

            async def patch(token: str, token_data: dict[str, Any]) -> None:
                broadcaster_id = await self._resolve_broadcaster_id(api, cfg.channel, token)
                self._ensure_channel_owner(cfg, token_data, broadcaster_id)
                await api.update_redemption_status(
                    broadcaster_id, target_reward, target_redemption, status, token
                )

            try:
                await patch(access_token, tokens)
            except HelixError as exc:
                if exc.status_code == 401 and self._is_broadcaster_mismatch_text(str(exc)):
                    raise self._channel_owner_mismatch_error(cfg) from exc
                if exc.status_code != 401:
                    raise
                tokens = await manager.force_refresh()
                access_token = str(tokens.get("access_token") or "")
                await patch(access_token, tokens)
        except Exception as exc:  # noqa: BLE001
            self.log.warning(
                "[баллы] не удалось обновить статус заявки %s (%s): %s",
                target_redemption,
                status,
                exc,
            )
            return False
        self.log.info("[баллы] заявка %s отмечена %s", target_redemption, status)
        return True

    def schedule_redemption_status(
        self,
        redemption_id: str,
        reward_id: str,
        status: str,
    ) -> None:
        """Запланировать PATCH статуса заявки в event loop, не блокируя воркеры TTS."""
        loop = self._loop
        if loop is None or not loop.is_running():
            return
        try:
            future = asyncio.run_coroutine_threadsafe(
                self.update_redemption_status(redemption_id, reward_id, status),
                loop,
            )
        except Exception as exc:  # noqa: BLE001
            self.log.warning("[баллы] не удалось запланировать обновление статуса заявки: %s", exc)
            return

        def _done(done_future: Any) -> None:
            try:
                error = done_future.exception()
            except Exception:  # noqa: BLE001
                return
            if error is not None:
                self.log.warning("[баллы] ошибка обновления статуса заявки: %s", error)

        future.add_done_callback(_done)

    def _token_scopes(self, cfg: Config | None = None) -> set[str]:
        cfg = cfg or self.store.get()
        info = self.token_store.info(cfg.twitch_client_id)
        if not info.get("authorized"):
            return set()
        return {str(scope) for scope in (info.get("scopes") or [])}

    def invalidate_reward_cache(self) -> None:
        self._manageable_reward_ids = None

    @staticmethod
    def _is_broadcaster_mismatch_text(text: str) -> bool:
        low = str(text or "").lower()
        return (
            "must match the user id found in the request" in low
            or (
                "broadcaster_id" in low
                and ("oauth token" in low or "must match" in low or "user id" in low)
            )
        )

    def _channel_owner_mismatch_error(
        self, cfg: Config, token_login: str = ""
    ) -> ValueError:
        info = self.token_store.info(cfg.twitch_client_id)
        login = token_login or str(info.get("login") or "?")
        return ValueError(
            "Награды Channel Points доступны только под аккаунтом канала. "
            f"Вход выполнен как «{login}», а выбран канал «{cfg.channel}» — "
            "войдите под аккаунтом стримера или выберите свой канал. "
            "Вход в чат при этом не сбрасывается."
        )

    def _ensure_channel_owner(
        self,
        cfg: Config,
        tokens: dict[str, Any],
        broadcaster_id: str,
    ) -> None:
        info = self.token_store.info(cfg.twitch_client_id)
        token_user_id = str(tokens.get("user_id") or info.get("user_id") or "").strip()
        token_login = str(tokens.get("login") or info.get("login") or "?")
        if token_user_id and broadcaster_id and token_user_id != str(broadcaster_id):
            raise self._channel_owner_mismatch_error(cfg, token_login)

    def require_manage_redemptions(self) -> None:
        self._require_channel_points_access("manage")

    def _require_channel_points_access(self, level: str) -> set[str]:
        cfg = self.store.get()
        info = self.token_store.info(cfg.twitch_client_id)
        if not info.get("authorized"):
            raise ValueError("Нет авторизации Twitch — войдите с Twitch в панели.")
        scopes = {str(scope) for scope in (info.get("scopes") or [])}
        if level == "manage":
            if "channel:manage:redemptions" not in scopes:
                raise ValueError(
                    "Нужно право channel:manage:redemptions — разрешите управление наградами."
                )
            return scopes
        if not ({"channel:read:redemptions", "channel:manage:redemptions"} & scopes):
            raise ValueError(
                "Нет доступа к чтению наград — разрешите доступ в настройках."
            )
        return scopes

    async def _resolve_broadcaster_id(
        self,
        api: TwitchApi,
        channel_login: str,
        access_token: str,
    ) -> str:
        client = self._twitch_client
        if client is not None and client.broadcaster_user_id:
            return client.broadcaster_user_id
        channel = await api.get_user_by_login(channel_login, access_token)
        if not channel:
            raise ValueError(f"Канал Twitch не найден: {channel_login}")
        return str(channel.get("id") or "")

    # ------------------------------------------------------------------ emergency stop

    def request_emergency_stop(self, reason: str) -> None:
        """Узкий callback из tts-generation: планирует аварийную остановку бота."""
        loop = self._loop
        if loop is not None and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(self.emergency_stop(reason), loop)

            def _done(done_future: Any) -> None:
                try:
                    done_future.result()
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("[бот] ошибка аварийной остановки: %s", exc)

            future.add_done_callback(_done)
        else:
            self.log.error("[бот] остановлен: %s", reason)
            self._set_bot_state("error", f"Остановлен: {reason}")

    async def emergency_stop(self, reason: str) -> None:
        try:
            await self._stop_twitch_task()
        except Exception as exc:  # noqa: BLE001
            self.log.warning("[бот] ошибка остановки задач при аварийной остановке: %s", exc)
        self._skip(announce=False, reason=SKIP_REASON_EMERGENCY_STOP)
        self._eventsub_state = "stopped"
        self._eventsub_message = ""
        self._irc_state = "stopped"
        self._irc_message = ""
        self.log.error("[бот] остановлен: %s", reason)
        self._set_bot_state("error", f"Остановлен: {reason}")
