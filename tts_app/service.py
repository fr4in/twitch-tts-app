"""Ядро приложения: связывает Twitch, правила, TTS-очередь, звук и панель."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any, Callable

from . import __version__, paths
from .config import DEFAULT_TWITCH_CLIENT_ID, Config, ConfigStore, public_config_dict
from .events import EventBus
from .hotkeys import hotkey_binding_error
from .logging_utils import RingLogHandler, make_logger
from .pipeline import ACTIVE_STATUSES, TtsPipeline
from .providers_facade import ProviderFacade
from .secrets import load_or_create_api_token
from .tts.audio import list_output_devices
from .tts.providers import CloudTtsStore
from .tts.registry import VoiceRegistry
from .twitch.auth import (
    DEVICE_IDLE_STATUS,
    AuthError,
    DeviceCodeFlow,
    NetworkError,
    TokenManager,
    TokenStore,
)
from .twitch.eventsub import EventSubClient
from .twitch.irc_first_msg import FIRST_MSG_TIMEOUT, FirstMsgResolver, IrcFirstMsgClient
from .updater import UpdateError, UpdateManager
from .users import UserStore

MAX_CHAT_QUEUE = 1000
# Публичный refresh-токен Twitch живёт 30 дней, но каждый refresh выдаёт новый
# токен с новым сроком. Фоновое продление раз в 6 часов не даёт сессии истечь,
# пока приложение запущено (в том числе в трее).
REFRESH_KEEPALIVE_INTERVAL = 6 * 3600.0
REFRESH_KEEPALIVE_AGE = 12 * 3600.0


class _PipelineProperty:
    """Свойство-делегат к атрибуту TtsPipeline (чтение и присваивание)."""

    def __init__(self, attr: str, *, state: bool = False) -> None:
        self._attr = attr
        self._state = state

    def _target(self, service: TTSService) -> Any:
        return service._pipeline.state if self._state else service._pipeline

    def __get__(self, instance: TTSService | None, owner: type[TTSService] | None = None) -> Any:
        if instance is None:
            return self
        return getattr(self._target(instance), self._attr)

    def __set__(self, instance: TTSService, value: Any) -> None:
        setattr(self._target(instance), self._attr, value)


class TTSService:
    def __init__(
        self,
        *,
        config_path: Path | None = None,
        db_path: Path | None = None,
        models_dir: Path | None = None,
        tokens_path: Path | None = None,
        logs_dir: Path | None = None,
        legacy_users_path: Path | None = None,
        bus: EventBus | None = None,
        data_dir: Path | None = None,
        http_transport: Any = None,
        auth_transport: Any = None,
        cloud_store: CloudTtsStore | None = None,
        update_manager: UpdateManager | None = None,
    ) -> None:
        self.bus = bus or EventBus()
        self.ring_log = RingLogHandler(maxlen=500, on_record=self._on_log_record)
        self.log = make_logger(self.ring_log, logs_dir if logs_dir is not None else paths.LOGS_DIR)
        self.store = ConfigStore(config_path or paths.CONFIG_FILE)
        self.users = UserStore(db_path or paths.DB_FILE)
        self.users.migrate_legacy(legacy_users_path or paths.LEGACY_USERS_FILE)
        if data_dir is not None:
            resolved_data_dir = Path(data_dir)
        elif db_path is not None:
            resolved_data_dir = Path(db_path).parent
        else:
            resolved_data_dir = paths.DATA_DIR
        self.data_dir = resolved_data_dir
        self.api_token = load_or_create_api_token(resolved_data_dir / "api_token")
        self.cloud_store = cloud_store or CloudTtsStore(resolved_data_dir / "cloud_tts.json")
        self.registry = VoiceRegistry(
            models_dir or paths.MODELS_DIR,
            data_dir=resolved_data_dir,
            transport=http_transport,
            provider_settings=self.cloud_store.get(),
        )
        self._apply_supertonic_speeds(self.store.get())
        self._providers = ProviderFacade(
            registry=self.registry,
            cloud_store=self.cloud_store,
            store=self.store,
            log=self.log,
            publish_status=self.publish_status,
        )
        self.token_store = TokenStore(tokens_path or paths.TOKENS_FILE)
        self._auth_transport = auth_transport

        self._loop: asyncio.AbstractEventLoop | None = None
        self._twitch_task: asyncio.Task | None = None
        self._twitch_client: EventSubClient | None = None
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

        self.stats: dict[str, Any] = {
            "accepted": 0,
            "spoken": 0,
            "skipped": 0,
            "errors": 0,
            "started_at": time.time(),
        }
        self._pipeline = TtsPipeline(
            store=self.store,
            registry=self.registry,
            cloud_store=self.cloud_store,
            users=self.users,
            log=self.log,
            stats=self.stats,
            publish=self._publish,
            publish_status=self.publish_status,
            publish_jobs=self.publish_jobs,
            on_emergency_stop=self._request_emergency_stop,
        )

        self._config_listeners: list[Callable[[Config, Config], None]] = []
        # Назначается desktop.py: показать/поднять окно приложения (для трея и второго запуска).
        self.on_show_window: Callable[[], bool] | None = None
        # Назначается desktop.py: штатно завершить приложение после установки обновления.
        self.on_quit_app: Callable[[], None] | None = None
        self.update_manager = update_manager or UpdateManager()
        self.update_manager.set_on_state(self._on_update_state)
        # Назначается desktop.py для обычного запуска с окном: не запускать бота,
        # пока не решён вопрос с доступным обновлением.
        self.defer_autostart_for_updates = False
        self._autostart_waiting_for_update = False

    # ------------------------------------------------------------------ pipeline compatibility

    gen_queue = _PipelineProperty("gen_queue")
    play_queue = _PipelineProperty("play_queue")
    last_used = _PipelineProperty("last_used")

    jobs = _PipelineProperty("jobs", state=True)
    _jobs_lock = _PipelineProperty("_jobs_lock", state=True)
    _cancel_events = _PipelineProperty("_cancel_events", state=True)
    _timing_marks = _PipelineProperty("_timing_marks", state=True)
    _current_play_job = _PipelineProperty("current_play_job", state=True)
    _overlay_lock = _PipelineProperty("_overlay_lock", state=True)
    _overlay_audio = _PipelineProperty("_overlay_audio", state=True)

    _workers_stop = _PipelineProperty("_workers_stop")
    _workers_started = _PipelineProperty("_workers_started")
    _workers_lock = _PipelineProperty("_workers_lock")
    _recent_messages = _PipelineProperty("_recent_messages")
    _fast_chat_times = _PipelineProperty("_fast_chat_times")
    _fast_chat_skips = _PipelineProperty("_fast_chat_skips")
    _fast_chat_last_log_at = _PipelineProperty("_fast_chat_last_log_at")
    _last_voiced_at = _PipelineProperty("_last_voiced_at")
    _synthesis_error_times = _PipelineProperty("_synthesis_error_times")
    _emergency_stop_scheduled = _PipelineProperty("_emergency_stop_scheduled")

    @property
    def _state(self) -> Any:
        return self._pipeline.state

    @_state.setter
    def _state(self, value: Any) -> None:
        self._pipeline.state = value

    # ------------------------------------------------------------------ logging/events

    def _on_log_record(self, item: dict[str, Any]) -> None:
        self.bus.publish("log", item)

    def _publish(self, event_type: str, data: Any) -> None:
        self.bus.publish(event_type, data)

    def publish_status(self) -> None:
        self._publish("status", self.get_status())

    def publish_jobs(self) -> None:
        self._publish("jobs", self.jobs_snapshot())

    def publish_users(self) -> None:
        self._publish("users", {"users": [u.to_dict() for u in self.users.list_users()]})

    def publish_auth(self) -> None:
        self._publish("auth", self.auth_status())

    def _on_update_state(self, state: dict[str, Any]) -> None:
        self._publish("update", state)
        current = str(state.get("state") or "")
        if current == "available" and self.store.get().updates.auto_install:
            try:
                self.update_manager.download(background=True)
            except UpdateError as exc:
                self.log.warning("[обновления] не удалось начать автозагрузку: %s", exc)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("[обновления] ошибка автозагрузки: %s", exc)
        if self._autostart_waiting_for_update and current in ("up_to_date", "error"):
            self._release_deferred_autostart(current)

    def add_config_listener(self, callback: Callable[[Config, Config], None]) -> None:
        self._config_listeners.append(callback)

    # ------------------------------------------------------------------ lifecycle

    def _auth_serial_lock(self) -> asyncio.Lock:
        """Общий lock токенов для бота, фонового продления и logout в текущем loop."""
        loop = asyncio.get_running_loop()
        if self._auth_lock is None or self._auth_lock_loop is not loop:
            self._auth_lock = asyncio.Lock()
            self._auth_lock_loop = loop
        return self._auth_lock

    async def startup(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.bus.bind_loop(self._loop)
        self._start_workers()
        if self._token_keepalive_task is None or self._token_keepalive_task.done():
            self._token_keepalive_task = asyncio.create_task(
                self._token_keepalive_loop(), name="token-keepalive"
            )
        await self._auto_start()

    async def shutdown(self) -> None:
        await self._stop_token_keepalive()
        await self._cancel_oauth()
        await self._stop_twitch_task()
        self._stop_workers()
        try:
            self.users.close()
        except Exception:
            pass

    async def _stop_token_keepalive(self) -> None:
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

    def _start_workers(self) -> None:
        self._pipeline.start_workers()

    def _stop_workers(self) -> None:
        self._pipeline.stop_workers()

    async def _auto_start(self) -> None:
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
            await self.start_bot()
        except Exception as exc:  # noqa: BLE001
            self.log.warning("[бот] автозапуск не удался: %s", exc)

    def _release_deferred_autostart(self, reason: str) -> None:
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
        await self._auto_start()

    # ------------------------------------------------------------------ bot state / auth

    def _set_bot_state(self, state: str, message: str) -> None:
        self.bot_state = state
        self.bot_message = message
        self.publish_status()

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
                raise ValueError("Сохранённый токен Twitch относится к другому приложению — войдите с Twitch заново")
            raise ValueError("Нет авторизации Twitch")
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
            self.bus.bind_loop(self._loop)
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
            client = IrcFirstMsgClient(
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
            self.handle_chat_event(event)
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

    async def _chat_consumer_loop(self, chat_queue: asyncio.Queue) -> None:
        while True:
            received_at, event = await chat_queue.get()
            try:
                first_msg = await self.first_msg_resolver.resolve_event(event, FIRST_MSG_TIMEOUT)
                self.handle_chat_event(event, first_msg=first_msg, received_at=received_at)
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
        self.skip(announce=False)
        self._reset_chat_guards()
        self._eventsub_state = "stopped"
        self._eventsub_message = ""
        self._irc_state = "stopped"
        self._irc_message = ""
        if was_running:
            self.log.info("[бот] остановлен")
        self._set_bot_state("stopped", "Бот остановлен")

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
            self.publish_auth()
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
        self.publish_auth()
        return True

    async def start_auth(self) -> dict[str, Any]:
        cfg = self.store.get()
        if not cfg.twitch_client_id:
            raise ValueError("Не задан Client ID приложения Twitch в настройках.")
        current = self._oauth_flow
        if (
            current is not None
            and current.status.get("state") == "waiting"
            and current.client_id == cfg.twitch_client_id
            and current.client_secret == cfg.twitch_client_secret
        ):
            return current.status_dict()
        await self._cancel_oauth()
        flow = DeviceCodeFlow(
            self.token_store,
            cfg.twitch_client_id,
            cfg.twitch_client_secret,
            on_finished=self._on_oauth_finished,
            transport=self._auth_transport,
        )
        self._oauth_flow = flow
        try:
            status = await flow.start()
        except Exception:
            if self._oauth_flow is flow:
                self._oauth_flow = None
            raise
        self.log.info(
            "[oauth] запрошен код устройства (%s)",
            "конфиденциальный клиент" if cfg.twitch_client_secret else "публичный клиент",
        )
        self.publish_auth()
        return status

    async def cancel_auth(self) -> dict[str, Any]:
        await self._cancel_oauth()
        self.log.info("[oauth] ожидание входа отменено")
        self.publish_auth()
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
        elif state == "failed":
            self.log.warning("[oauth] авторизация не завершена: %s", status.get("message") or "")
        self.publish_auth()
        if state == "done":
            cfg = self.store.get()
            if self._bot_running():
                await self.stop_bot()
                try:
                    await self.start_bot()
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("[бот] не удалось перезапустить после авторизации: %s", exc)
            elif cfg.channel and cfg.auto_start:
                try:
                    await self.start_bot()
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
        self.publish_auth()

    # ------------------------------------------------------------------ config

    @staticmethod
    def _validate_hotkeys_patch(old: Config, patch: dict[str, Any]) -> None:
        raw = patch.get("hotkeys") if isinstance(patch, dict) else None
        if not isinstance(raw, dict):
            return
        old_values = old.hotkeys.model_dump()
        new_values = dict(old_values)
        for field in ("enabled", "start", "stop", "skip"):
            if field not in raw:
                continue
            if field == "enabled":
                new_values[field] = bool(raw[field])
            else:
                new_values[field] = str(raw[field] or "").strip()
        for field in ("start", "stop", "skip"):
            if new_values[field] != old_values[field]:
                error = hotkey_binding_error(new_values[field])
                if error:
                    raise ValueError(f"Хоткей {field}: {error}")
        if not old_values["enabled"] and new_values["enabled"]:
            for field in ("start", "stop", "skip"):
                error = hotkey_binding_error(new_values[field])
                if error:
                    raise ValueError(f"Хоткей {field}: {error}")

    async def apply_config(self, patch: dict[str, Any]) -> Config:
        patch = dict(patch or {})
        clear_secret = bool(patch.pop("twitch_client_secret_clear", False))
        patch.pop("twitch_client_secret_set", None)
        if "twitch_client_secret" in patch:
            patch["twitch_client_secret"] = str(patch.get("twitch_client_secret") or "").strip()
        if clear_secret and not patch.get("twitch_client_secret"):
            # Явное удаление сохранённого секрета (возврат к публичному клиенту).
            patch["twitch_client_secret"] = ""
        elif "twitch_client_secret" in patch and not patch.get("twitch_client_secret"):
            # Пустое поле из панели означает «не менять сохранённый секрет».
            patch.pop("twitch_client_secret", None)
        old = self.store.get()
        self._validate_hotkeys_patch(old, patch)
        new = self.store.update(patch)
        self._apply_supertonic_speeds(new)
        self._publish("config", public_config_dict(new))
        self.log.info("[настройки] сохранены")
        for listener in list(self._config_listeners):
            try:
                listener(old, new)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("[настройки] обработчик не сработал: %s", exc)
        auth_changed = (
            old.twitch_client_id != new.twitch_client_id
            or old.twitch_client_secret != new.twitch_client_secret
        )
        if auth_changed:
            # Активный вход был привязан к старому Client ID/Secret — сбрасываем.
            await self._cancel_oauth()
            async with self._auth_serial_lock():
                self.publish_auth()
        connection_changed = old.channel != new.channel or auth_changed
        if connection_changed and self._bot_running():
            await self.stop_bot()
            if new.channel:
                try:
                    await self.start_bot()
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("[бот] не удалось перезапустить: %s", exc)
        else:
            self.publish_status()
        return new

    # ------------------------------------------------------------------ облачные TTS

    def _apply_supertonic_speeds(self, cfg: Config) -> None:
        engine = self.registry.supertonic
        engine.speed = float(cfg.supertonic_speed)
        engine.voice_speeds = {
            alias.upper(): float(speed)
            for alias, speed in cfg.supertonic_speeds.items()
            if alias
        }

    def _apply_cloud_settings(self) -> None:
        self._providers._apply_cloud_settings()

    def providers_snapshot(self) -> dict[str, Any]:
        return self._providers.providers_snapshot()

    def update_provider(self, provider_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        return self._providers.update_provider(provider_id, patch)

    def check_provider(self, provider_id: str) -> dict[str, Any]:
        return self._providers.check_provider(provider_id)

    def refresh_provider_voices(self, provider_id: str) -> dict[str, Any]:
        return self._providers.refresh_provider_voices(provider_id)

    def update_fallback(self, patch: dict[str, Any]) -> dict[str, Any]:
        return self._providers.update_fallback(patch)

    def add_fish_voice(self, name: str, voice_id: str) -> dict[str, Any]:
        return self._providers.add_fish_voice(name, voice_id)

    def calibrate_fish_voice(self, alias: str) -> dict[str, Any]:
        return self._providers.calibrate_fish_voice(alias)

    def remove_fish_voice(self, alias: str) -> dict[str, Any]:
        return self._providers.remove_fish_voice(alias)

    def update_fish_voice(self, alias: str, patch: dict[str, Any]) -> dict[str, Any]:
        return self._providers.update_fish_voice(alias, patch)

    # ------------------------------------------------------------------ chat pipeline

    def _reset_chat_guards(self) -> None:
        self._pipeline.reset_chat_guards()

    def _skip_fast_message(self, event_time: float) -> None:
        self._pipeline._skip_fast_message(event_time)

    def handle_chat_event(
        self,
        event: dict[str, Any],
        *,
        first_msg: bool = False,
        received_at: float | None = None,
    ) -> None:
        self._pipeline.handle_chat_event(
            event, first_msg=first_msg, received_at=received_at
        )

    def _update_job(self, job_id: str, **fields: Any) -> None:
        self._pipeline._update_job(job_id, **fields)

    def jobs_snapshot(self) -> list[dict[str, Any]]:
        return self._pipeline.jobs_snapshot()

    # ------------------------------------------------------------------ workers

    def _process_audio(self, pcm: bytes, *, bypass: bool = False) -> bytes:
        """Обработка звука перед воспроизведением; выключена — байт-в-байт."""
        return self._pipeline._process_audio(pcm, bypass=bypass)

    def _engine_label(self, engine: str | None) -> str:
        return self._pipeline._engine_label(engine)

    def _announce_latency(
        self, entry: dict[str, Any], engine: str, timings: dict[str, Any]
    ) -> None:
        self._pipeline._announce_latency(entry, engine, timings)

    def _record_first_sound(self, job_id: str, elapsed_ms: float) -> None:
        self._pipeline._record_first_sound(job_id, elapsed_ms)

    def overlay_started(self, job_id: str) -> None:
        """Overlay сообщил, что реально начал воспроизводить фразу."""
        self._pipeline.overlay_started(job_id)

    def _fallback_voice_for(self, voice: str) -> str | None:
        """Локальный голос для резерва, если отказал облачный синтез."""
        return self._pipeline._fallback_voice_for(voice)

    def _record_synthesis_error(self, message: str) -> None:
        self._pipeline._record_synthesis_error(message)

    def _request_emergency_stop(self, reason: str) -> None:
        """Узкий callback из tts-generation: планирует аварийную остановку бота."""
        loop = self._loop
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._emergency_stop(reason), loop)
        else:
            self.log.error("[бот] остановлен: %s", reason)
            self._set_bot_state("error", f"Остановлен: {reason}")

    async def _emergency_stop(self, reason: str) -> None:
        try:
            await self._stop_twitch_task()
        except Exception as exc:  # noqa: BLE001
            self.log.warning("[бот] ошибка остановки задач при аварийной остановке: %s", exc)
        self.skip(announce=False)
        self._eventsub_state = "stopped"
        self._eventsub_message = ""
        self._irc_state = "stopped"
        self._irc_message = ""
        self.log.error("[бот] остановлен: %s", reason)
        self._set_bot_state("error", f"Остановлен: {reason}")

    def _generation_loop(self) -> None:
        self._pipeline._generation_loop()

    def _store_overlay_audio(self, job_id: str, wav: bytes) -> None:
        self._pipeline._store_overlay_audio(job_id, wav)

    def get_overlay_audio(self, job_id: str) -> bytes | None:
        return self._pipeline.get_overlay_audio(job_id)

    def _job_public(self, job_id: str) -> dict[str, Any] | None:
        return self._pipeline._job_public(job_id)

    def _playback_loop(self) -> None:
        self._pipeline._playback_loop()

    def skip(self, announce: bool = True) -> None:
        self._pipeline.skip(announce=announce)

    def overlay_played(self, job_id: str) -> None:
        self._pipeline.overlay_played(job_id)

    # ------------------------------------------------------------------ voice test

    def synthesize_test(self, voice: str, text: str, *, bypass_processing: bool = False) -> bytes:
        return self._pipeline.synthesize_test(
            voice, text, bypass_processing=bypass_processing
        )

    # ------------------------------------------------------------------ updates

    def get_update_status(self) -> dict[str, Any]:
        return self.update_manager.status()

    def check_updates(self) -> dict[str, Any]:
        return self.update_manager.check(background=True)

    def dismiss_update_prompt(self) -> dict[str, Any]:
        self._release_deferred_autostart("обновление отложено")
        return self.update_manager.status()

    def download_update(self) -> dict[str, Any]:
        try:
            return self.update_manager.download(background=True)
        except UpdateError as exc:
            raise ValueError(str(exc)) from exc

    def install_update(self) -> dict[str, Any]:
        if self.on_quit_app is None:
            raise ValueError("Установка обновления доступна только в окне приложения")
        try:
            return self.update_manager.install(on_quit=self.on_quit_app)
        except UpdateError as exc:
            raise ValueError(str(exc)) from exc

    # ------------------------------------------------------------------ snapshots

    def get_status(self) -> dict[str, Any]:
        cfg = self.store.get()
        auth = self.auth_status()
        jobs = self._state.jobs_snapshot()
        active = [job for job in jobs if job["status"] in ACTIVE_STATUSES]
        current = next((job for job in active if job["status"] == "playing"), None)
        return {
            "version": __version__,
            "running": self._bot_running(),
            "bot_state": self.bot_state,
            "bot_message": self.bot_message,
            "channel": cfg.channel,
            "auth": {
                "authorized": auth["tokens"]["authorized"],
                "login": auth["tokens"]["login"],
                "flow_state": auth["flow"]["state"],
                "flow_message": auth["flow"]["message"],
            },
            "audio": {"output": cfg.audio.output, "device": cfg.audio.device},
            "queue": {
                "generation": self.gen_queue.qsize(),
                "playback": self.play_queue.qsize(),
            },
            "active_jobs": active,
            "current_job": current,
            "stats": dict(self.stats),
            "voices": len(self.registry.available_aliases()),
            "default_voice": cfg.default_voice,
            "hotkeys": cfg.hotkeys.model_dump(),
        }

    def audio_devices(self) -> list[dict[str, Any]]:
        return list_output_devices()
