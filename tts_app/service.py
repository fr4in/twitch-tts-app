"""Ядро приложения: связывает Twitch, правила, TTS-очередь, звук и панель."""

from __future__ import annotations

import asyncio
import logging
import os
import queue
import threading
import time
import uuid
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any, Callable

from . import __version__, paths
from .config import Config, ConfigStore, DEFAULT_TWITCH_CLIENT_ID, public_config_dict
from .secrets import load_or_create_api_token
from .events import EventBus
from .hotkeys import hotkey_binding_error
from .logging_utils import RingLogHandler, make_logger
from .models import TtsJob
from .rules import evaluate_message
from .tts.audio import list_output_devices, play_pcm, resolve_output_device
from .tts.audio_fx import process_pcm
from .tts.audio_utils import OUTPUT_RATE, pcm16_to_wav
from .tts.providers import CloudTtsStore, VoiceUnavailableError
from .tts.registry import VoiceRegistry
from .updater import UpdateError, UpdateManager
from .twitch.auth import (
    DEVICE_IDLE_STATUS,
    AuthError,
    DeviceCodeFlow,
    NetworkError,
    TokenManager,
    TokenStore,
)
from .twitch.chat import parse_chat_event
from .twitch.eventsub import EventSubClient
from .twitch.irc_first_msg import FIRST_MSG_TIMEOUT, FirstMsgResolver, IrcFirstMsgClient
from .users import UserStore
from .voice_aliases import normalize_voice_alias

ACTIVE_STATUSES = ("queued", "synthesizing", "ready", "playing")
TERMINAL_STATUSES = ("done", "skipped", "error")
MAX_HISTORY_JOBS = 120
MAX_OVERLAY_AUDIO = 40
OVERLAY_AUDIO_TTL = 900.0
MAX_CHAT_QUEUE = 1000
FAST_CHAT_LOG_INTERVAL = 5.0
SYNTH_ERROR_WINDOW = 60.0
SYNTH_ERROR_LIMIT = 3
# Публичный refresh-токен Twitch живёт 30 дней, но каждый refresh выдаёт новый
# токен с новым сроком. Фоновое продление раз в 6 часов не даёт сессии истечь,
# пока приложение запущено (в том числе в трее).
REFRESH_KEEPALIVE_INTERVAL = 6 * 3600.0
REFRESH_KEEPALIVE_AGE = 12 * 3600.0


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

        self.gen_queue: queue.Queue = queue.Queue()
        self.play_queue: queue.Queue = queue.Queue()
        self._workers_stop = threading.Event()
        self._workers_started = False
        self._workers_lock = threading.Lock()

        self._jobs_lock = threading.RLock()
        self.jobs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._cancel_events: dict[str, threading.Event] = {}
        self._timing_marks: dict[str, dict[str, Any]] = {}
        self._current_play_job: str | None = None
        self.last_used: dict[str, float] = {}
        self._recent_messages: OrderedDict[str, bool] = OrderedDict()
        self._fast_chat_times: deque[float] = deque()
        self._fast_chat_skips = 0
        self._fast_chat_last_log_at = 0.0
        self._last_voiced_at: float | None = None
        self._synthesis_error_times: deque[float] = deque()
        self._emergency_stop_scheduled = False

        self.stats: dict[str, Any] = {
            "accepted": 0,
            "spoken": 0,
            "skipped": 0,
            "errors": 0,
            "started_at": time.time(),
        }

        self._overlay_lock = threading.Lock()
        self._overlay_audio: OrderedDict[str, tuple[bytes, float]] = OrderedDict()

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
        with self._workers_lock:
            if self._workers_started:
                return
            self._workers_started = True
            self._workers_stop.clear()
            threading.Thread(target=self._generation_loop, name="tts-generation", daemon=True).start()
            threading.Thread(target=self._playback_loop, name="tts-playback", daemon=True).start()

    def _stop_workers(self) -> None:
        with self._workers_lock:
            if not self._workers_started:
                return
            self._workers_started = False
        self._workers_stop.set()
        with self._jobs_lock:
            for job_id in list(self._cancel_events):
                self._cancel_events[job_id].set()
        self.gen_queue.put(None)
        self.play_queue.put(None)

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
        self.registry.configure_cloud(self.cloud_store.get())
        self.publish_status()

    def providers_snapshot(self) -> dict[str, Any]:
        settings = self.cloud_store.get()
        return {
            "providers": [self.registry.provider_describe(pid) for pid in self.registry.provider_ids()],
            "fallback": {
                "to_local": bool(settings.fallback_to_local),
                "voice": settings.fallback_voice,
            },
            "local_voices": self.registry.local_voices(),
        }

    def update_provider(self, provider_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        provider = self.registry.get_provider(provider_id)
        clean_patch = {key: value for key, value in (patch or {}).items() if value is not None}
        provider.validate_patch(clean_patch)
        self.cloud_store.update_provider(provider_id, clean_patch)
        self._apply_cloud_settings()
        changed = ", ".join(sorted(clean_patch.keys())) or "без изменений"
        self.log.info("[облако] %s: настройки сохранены (%s)", provider.display_name, changed)
        return self.registry.provider_describe(provider_id)

    def check_provider(self, provider_id: str) -> dict[str, Any]:
        provider = self.registry.get_provider(provider_id)
        health = provider.check_health(force=True)
        self.log.info(
            "[облако] %s: проверка — %s", provider.display_name, health.get("message") or health.get("ok")
        )
        return self.registry.provider_describe(provider_id)

    def refresh_provider_voices(self, provider_id: str) -> dict[str, Any]:
        provider = self.registry.get_provider(provider_id)
        result = provider.refresh_voices()
        self.registry.refresh_catalog()
        self.log.info("[облако] %s: %s", provider.display_name, result.get("message") or "голоса обновлены")
        self.publish_status()
        data = self.registry.provider_describe(provider_id)
        data["message"] = result.get("message") or ""
        return data

    def update_fallback(self, patch: dict[str, Any]) -> dict[str, Any]:
        current = self.cloud_store.get()
        to_local = current.fallback_to_local
        if "to_local" in (patch or {}) and patch["to_local"] is not None:
            to_local = bool(patch["to_local"])
        voice = current.fallback_voice
        if "voice" in (patch or {}) and patch["voice"] is not None:
            voice = normalize_voice_alias(patch["voice"])
            if voice and voice not in set(self.registry.local_available_aliases()):
                raise ValueError(f"Локальный голос недоступен: {voice}")
        self.cloud_store.update_fallback({"fallback_to_local": to_local, "fallback_voice": voice})
        self._apply_cloud_settings()
        self.log.info(
            "[облако] резерв: %s%s",
            "включён" if to_local else "выключен",
            f" ({voice})" if voice else "",
        )
        settings = self.cloud_store.get()
        return {"to_local": bool(settings.fallback_to_local), "voice": settings.fallback_voice}

    def add_fish_voice(self, name: str, voice_id: str) -> dict[str, Any]:
        provider = self.registry.get_provider("fish")
        entry = provider.add_voice(name, voice_id)
        self.registry.refresh_catalog()
        self.log.info("[облако] Fish Audio: добавлен голос «%s» (%s)", entry["name"], entry["alias"])
        try:
            # Новый голос сразу получает авто-профиль; если Fish недоступен,
            # остаётся безопасная чистка по умолчанию и калибровка при первом синтезе.
            profile_entry = provider.calibrate_voice(entry["alias"])
            self.log.info(
                "[облако] Fish Audio: автонастройка «%s» — скорость %.2f×, громкость %.1f дБ",
                entry["name"],
                float(profile_entry["settings"]["speed"]),
                float(profile_entry["settings"]["volume"]),
            )
        except Exception as exc:  # noqa: BLE001
            self.log.warning(
                "[облако] Fish Audio: автокалибровка «%s» не удалась: %s",
                entry["name"],
                exc,
            )
        self.publish_status()
        return self.registry.provider_describe("fish")

    def calibrate_fish_voice(self, alias: str) -> dict[str, Any]:
        provider = self.registry.get_provider("fish")
        provider.calibrate_voice(alias)
        self.registry.refresh_catalog()
        self.log.info("[облако] Fish Audio: голос «%s» перекалиброван", alias)
        self.publish_status()
        return self.registry.provider_describe("fish")

    def remove_fish_voice(self, alias: str) -> dict[str, Any]:
        provider = self.registry.get_provider("fish")
        entry = provider.remove_voice(alias)
        self.registry.refresh_catalog()
        self.log.info("[облако] Fish Audio: убран голос «%s»", entry["name"])
        self.publish_status()
        return self.registry.provider_describe("fish")

    def update_fish_voice(self, alias: str, patch: dict[str, Any]) -> dict[str, Any]:
        provider = self.registry.get_provider("fish")
        entry = provider.update_voice(alias, patch)
        self.registry.refresh_catalog()
        self.log.info("[облако] Fish Audio: настройки голоса «%s» обновлены", entry["name"])
        return self.registry.provider_describe("fish")

    # ------------------------------------------------------------------ chat pipeline

    def _reset_chat_guards(self) -> None:
        self._fast_chat_times.clear()
        self._fast_chat_skips = 0
        self._fast_chat_last_log_at = 0.0
        self._last_voiced_at = None
        self._synthesis_error_times.clear()
        self._emergency_stop_scheduled = False

    def _skip_fast_message(self, event_time: float) -> None:
        self.stats["skipped"] += 1
        self._fast_chat_skips += 1
        if (
            self._fast_chat_last_log_at <= 0.0
            or event_time - self._fast_chat_last_log_at >= FAST_CHAT_LOG_INTERVAL
        ):
            self.log.info(
                "[бот] чат слишком быстрый: пропущено %d сообщений", self._fast_chat_skips
            )
            self._fast_chat_last_log_at = event_time
            self._fast_chat_skips = 0
            self.publish_status()

    def handle_chat_event(
        self,
        event: dict[str, Any],
        *,
        first_msg: bool = False,
        received_at: float | None = None,
    ) -> None:
        cfg = self.store.get()
        msg = parse_chat_event(event, cfg.channel)
        if msg is None:
            return
        if msg.message_id:
            if msg.message_id in self._recent_messages:
                return
            self._recent_messages[msg.message_id] = True
            while len(self._recent_messages) > 2000:
                self._recent_messages.popitem(last=False)

        # Локальную таблицу chatters продолжаем вести для статистики, но
        # is_first_msg теперь определяется только настоящим тегом first-msg из IRC.
        self.users.mark_chatter_seen(msg.nick)
        msg.is_first_msg = bool(first_msg)
        user_entry = self.users.get_user(msg.nick)
        decision = evaluate_message(
            msg,
            cfg,
            user_entry,
            self.registry.available_aliases(),
            self.last_used,
            time.time(),
        )
        for line in decision.log_lines:
            self.log.info(line)
        if not decision.accepted:
            return

        event_time = float(received_at) if received_at is not None else time.time()
        effective_limit = cfg.max_queue
        fast_mode = False
        fast_cfg = cfg.fast_chat
        if fast_cfg.enabled:
            self._fast_chat_times.append(event_time)
            cutoff = event_time - float(fast_cfg.window_sec)
            while self._fast_chat_times and self._fast_chat_times[0] < cutoff:
                self._fast_chat_times.popleft()
            fast_mode = len(self._fast_chat_times) > fast_cfg.threshold
            if fast_mode:
                effective_limit = fast_cfg.max_queue
                pause = float(fast_cfg.pause_sec)
                if (
                    pause > 0
                    and self._last_voiced_at is not None
                    and event_time - self._last_voiced_at < pause
                ):
                    self._skip_fast_message(event_time)
                    return
        elif self._fast_chat_times:
            self._fast_chat_times.clear()

        pending = self.gen_queue.qsize() + self.play_queue.qsize()
        if pending >= effective_limit:
            if fast_mode:
                self._skip_fast_message(event_time)
            else:
                self.stats["skipped"] += 1
                self.log.info(
                    "[бот] %s: очередь переполнена (%d), сообщение пропущено",
                    msg.nick,
                    effective_limit,
                )
                self.publish_status()
            return

        now = event_time
        self.last_used[msg.nick.lower()] = now
        self._last_voiced_at = now
        job_id = msg.message_id or uuid.uuid4().hex[:12]
        cancel_event = threading.Event()
        job = TtsJob(
            id=job_id,
            message_id=msg.message_id,
            nick=msg.nick,
            display_name=msg.display_name,
            level=decision.level,
            voice=decision.voice,
            text=decision.speak_text,
            created_at=now,
            cancel_event=cancel_event,
        )
        with self._jobs_lock:
            entry = {
                "id": job_id,
                "message_id": msg.message_id,
                "nick": msg.nick,
                "display_name": msg.display_name,
                "level": decision.level,
                "voice": decision.voice,
                "text": decision.tts_text,
                "speak_text": decision.speak_text,
                "status": "queued",
                "error": None,
                "engine": None,
                "timings": None,
                "created_at": now,
                "updated_at": now,
            }
            self.jobs[job_id] = entry
            self._cancel_events[job_id] = cancel_event
            self._trim_jobs_locked()
        self.stats["accepted"] += 1
        self.gen_queue.put(job)
        self.publish_jobs()
        self.publish_status()

    def _trim_jobs_locked(self) -> None:
        while len(self.jobs) > MAX_HISTORY_JOBS:
            removed = False
            for job_id, entry in list(self.jobs.items()):
                if entry["status"] in TERMINAL_STATUSES:
                    self.jobs.pop(job_id, None)
                    self._cancel_events.pop(job_id, None)
                    self._timing_marks.pop(job_id, None)
                    removed = True
                    break
            if not removed:
                break

    def _update_job(self, job_id: str, **fields: Any) -> None:
        with self._jobs_lock:
            entry = self.jobs.get(job_id)
            if entry is None:
                return
            entry.update(fields)
            entry["updated_at"] = time.time()
            if entry["status"] in TERMINAL_STATUSES:
                self._cancel_events.pop(job_id, None)
                self._timing_marks.pop(job_id, None)
        self.publish_jobs()

    def jobs_snapshot(self) -> list[dict[str, Any]]:
        with self._jobs_lock:
            return [dict(entry) for entry in self.jobs.values()]

    # ------------------------------------------------------------------ workers

    def _process_audio(self, pcm: bytes, *, bypass: bool = False) -> bytes:
        """Обработка звука перед воспроизведением; выключена — байт-в-байт."""
        if bypass or not pcm:
            return pcm
        cfg = self.store.get().audio_fx
        if not cfg.enabled:
            return pcm
        try:
            return process_pcm(pcm, enabled=True, preset=cfg.preset)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("[звук] обработка «%s» не применена: %s", cfg.preset, exc)
            return pcm

    def _engine_label(self, engine: str | None) -> str:
        if not engine:
            return "—"
        provider = self.registry.providers.get(engine)
        if provider is not None:
            model = provider.model
            return f"{engine}/{model}" if model else engine
        return str(engine)

    def _announce_latency(
        self, entry: dict[str, Any], engine: str, timings: dict[str, Any]
    ) -> None:
        label = self._engine_label(engine)
        line = (
            f"[задержка] {entry.get('nick') or '—'} → {label}: "
            f"синтез {timings.get('synth_ms', 0)} мс · "
            f"обработка {timings.get('fx_ms', 0)} мс · "
            f"очередь {timings.get('queue_ms', 0)} мс · "
            f"плеер {timings.get('play_wait_ms', 0)} мс · "
            f"всего {timings.get('total_ms', 0)} мс"
        )
        warn_ms = self.store.get().latency.warn_ms
        if timings.get("total_ms", 0) >= warn_ms:
            self.log.warning("%s (порог %d мс)", line, warn_ms)
        else:
            self.log.info("%s", line)
        self._publish(
            "latency",
            {
                "job_id": entry.get("id"),
                "nick": entry.get("nick") or "",
                "voice": entry.get("voice") or "",
                "engine": engine,
                "engine_label": label,
                "timings": dict(timings),
            },
        )

    def _record_first_sound(self, job_id: str, elapsed_ms: float) -> None:
        with self._jobs_lock:
            entry = self.jobs.get(job_id)
            if entry is None:
                return
            timings = dict(entry.get("timings") or {})
            if not timings or "first_sound_ms" in timings:
                return
            minimum = float(timings.get("total_ms", 0))
            timings["first_sound_ms"] = max(0, int(round(max(elapsed_ms, minimum))))
            entry["timings"] = timings
            entry["updated_at"] = time.time()
        self.publish_jobs()

    def overlay_started(self, job_id: str) -> None:
        """Overlay сообщил, что реально начал воспроизводить фразу."""
        now = time.time()
        with self._jobs_lock:
            entry = self.jobs.get(job_id)
            if entry is None or entry.get("status") != "playing":
                return
            created_at = float(entry.get("created_at") or now)
            if not entry.get("play_started_at"):
                entry["play_started_at"] = now
                entry["updated_at"] = now
        self._record_first_sound(job_id, (now - created_at) * 1000.0)
        self.publish_status()

    def _fallback_voice_for(self, voice: str) -> str | None:
        """Локальный голос для резерва, если отказал облачный синтез."""
        settings = self.cloud_store.get()
        if not settings.fallback_to_local:
            return None
        if not self.registry.is_cloud_alias(voice):
            return None
        preferred = settings.fallback_voice or self.store.get().default_voice
        return self.registry.choose_fallback_voice(preferred)

    def _record_synthesis_error(self, message: str) -> None:
        now = time.time()
        self._synthesis_error_times.append(now)
        cutoff = now - SYNTH_ERROR_WINDOW
        while self._synthesis_error_times and self._synthesis_error_times[0] < cutoff:
            self._synthesis_error_times.popleft()
        if self._emergency_stop_scheduled or len(self._synthesis_error_times) < SYNTH_ERROR_LIMIT:
            return
        self._emergency_stop_scheduled = True
        reason = (
            f"частые ошибки синтеза ({len(self._synthesis_error_times)} за "
            f"{int(SYNTH_ERROR_WINDOW)} с): {message[:200]}"
        )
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
        while not self._workers_stop.is_set():
            try:
                job = self.gen_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if job is None:
                break
            if job.cancel_event.is_set():
                self._update_job(job.id, status="skipped")
                continue
            self._update_job(job.id, status="synthesizing")
            gen_started = time.time()
            synth_started = time.perf_counter()
            fallback_fields: dict[str, Any] = {}
            try:
                pcm = self.registry.synthesize_pcm(job.voice, job.text, job.cancel_event)
            except Exception as exc:  # noqa: BLE001
                unavailable = isinstance(exc, VoiceUnavailableError)
                if not unavailable:
                    self._record_synthesis_error(str(exc))
                fallback_voice = self._fallback_voice_for(job.voice)
                if fallback_voice is None and unavailable:
                    # Голос удалён/недоступен у провайдера: переозвучиваем локальным
                    # голосом даже если общий резерв облака выключен.
                    settings = self.cloud_store.get()
                    preferred = settings.fallback_voice or self.store.get().default_voice
                    fallback_voice = self.registry.choose_fallback_voice(preferred)
                if fallback_voice is None:
                    self.stats["errors"] += 1
                    self.log.error("[озвучка] ошибка синтеза (%s, %s): %s", job.nick, job.voice, exc)
                    self._update_job(job.id, status="error", error=str(exc))
                    if unavailable:
                        self._publish("providers", {})
                    self.publish_status()
                    continue
                if unavailable:
                    self.log.warning(
                        "[озвучка] %s: голос %s недоступен (%s) — переозвучиваю голосом %s",
                        job.nick,
                        job.voice,
                        exc,
                        fallback_voice,
                    )
                    self._publish("providers", {})
                else:
                    self.log.warning(
                        "[озвучка] %s: облачный голос %s не сработал (%s) — говорю локальным %s",
                        job.nick,
                        job.voice,
                        exc,
                        fallback_voice,
                    )
                try:
                    pcm = self.registry.synthesize_pcm(fallback_voice, job.text, job.cancel_event)
                except Exception as exc2:  # noqa: BLE001
                    self.stats["errors"] += 1
                    self.log.error(
                        "[озвучка] ошибка резервного синтеза (%s, %s): %s", job.nick, fallback_voice, exc2
                    )
                    self._update_job(job.id, status="error", error=str(exc2))
                    self.publish_status()
                    continue
                fallback_fields = {
                    "fallback_from": job.voice,
                    "fallback_voice": fallback_voice,
                    "fallback_error": str(exc)[:300],
                }
            synth_ms = (time.perf_counter() - synth_started) * 1000.0
            if job.cancel_event.is_set() or not pcm:
                self._update_job(job.id, status="skipped")
                continue
            fx_started = time.perf_counter()
            pcm = self._process_audio(pcm)
            fx_ms = (time.perf_counter() - fx_started) * 1000.0
            actual_voice = fallback_fields.get("fallback_voice") or job.voice
            actual_info = self.registry.resolve(actual_voice)
            engine = actual_info.engine if actual_info is not None else ""
            with self._jobs_lock:
                self._timing_marks[job.id] = {
                    "queue_ms": max(0.0, (gen_started - job.created_at) * 1000.0),
                    "synth_ms": max(0.0, synth_ms),
                    "fx_ms": max(0.0, fx_ms),
                    "ready_at": time.time(),
                    "engine": engine,
                }
            self._update_job(job.id, status="ready", **fallback_fields)
            self.play_queue.put((job.id, pcm))

    def _store_overlay_audio(self, job_id: str, wav: bytes) -> None:
        now = time.time()
        with self._overlay_lock:
            self._overlay_audio[job_id] = (wav, now)
            while len(self._overlay_audio) > MAX_OVERLAY_AUDIO:
                self._overlay_audio.popitem(last=False)
            for key in list(self._overlay_audio.keys()):
                _, ts = self._overlay_audio[key]
                if now - ts > OVERLAY_AUDIO_TTL:
                    self._overlay_audio.pop(key, None)

    def get_overlay_audio(self, job_id: str) -> bytes | None:
        with self._overlay_lock:
            item = self._overlay_audio.get(job_id)
            return item[0] if item else None

    def _job_public(self, job_id: str) -> dict[str, Any] | None:
        with self._jobs_lock:
            entry = self.jobs.get(job_id)
            return dict(entry) if entry else None

    def _playback_loop(self) -> None:
        while not self._workers_stop.is_set():
            try:
                item = self.play_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                break
            job_id, pcm = item
            with self._jobs_lock:
                entry = self.jobs.get(job_id)
                cancel = self._cancel_events.get(job_id)
            if entry is None or cancel is None or cancel.is_set():
                if entry is not None:
                    self._update_job(job_id, status="skipped")
                continue
            cfg = self.store.get()
            dispatch_at = time.time()
            with self._jobs_lock:
                marks = self._timing_marks.pop(job_id, None) or {}
                job_entry = dict(self.jobs.get(job_id) or {})
            engine = str(marks.get("engine") or "")
            timings: dict[str, Any] = {}
            if marks:
                ready_at = float(marks.get("ready_at") or dispatch_at)
                queue_ms = max(0, int(round(marks.get("queue_ms", 0.0))))
                synth_ms = max(0, int(round(marks.get("synth_ms", 0.0))))
                fx_ms = max(0, int(round(marks.get("fx_ms", 0.0))))
                play_wait_ms = max(0, int(round((dispatch_at - ready_at) * 1000.0)))
                # Сумма этапов, а не отдельный wall-clock: цифры в логе всегда сходятся.
                timings = {
                    "queue_ms": queue_ms,
                    "synth_ms": synth_ms,
                    "fx_ms": fx_ms,
                    "play_wait_ms": play_wait_ms,
                    "total_ms": queue_ms + synth_ms + fx_ms + play_wait_ms,
                }
            timing_fields: dict[str, Any] = (
                {"engine": engine, "timings": timings} if timings else {}
            )
            duration_ms = max(0, int(round((len(pcm) / 2.0 / OUTPUT_RATE) * 1000.0)))
            playback_fields = {"duration_ms": duration_ms, "play_started_at": None}

            if cfg.audio.output == "overlay":
                wav = pcm16_to_wav(pcm, OUTPUT_RATE)
                self._store_overlay_audio(job_id, wav)
                self._update_job(
                    job_id, status="playing", **playback_fields, **timing_fields
                )
                self._current_play_job = job_id
                self._publish(
                    "overlay_play",
                    {"id": job_id, "url": f"/api/overlay/audio/{job_id}"},
                )
                if timings:
                    self._announce_latency(job_entry, engine, timings)
                self.publish_status()
                continue

            self._update_job(job_id, status="playing", **playback_fields, **timing_fields)
            self._current_play_job = job_id
            if timings:
                self._announce_latency(job_entry, engine, timings)
            self.publish_status()
            job_info = self._job_public(job_id) or job_entry

            def on_started() -> None:
                now = time.time()
                self._update_job(job_id, play_started_at=now)
                created_at = float(job_info.get("created_at") or now)
                self._record_first_sound(job_id, (now - created_at) * 1000.0)
                self.publish_status()

            try:
                finished = play_pcm(
                    pcm,
                    OUTPUT_RATE,
                    cancel,
                    cfg.audio.device,
                    on_error=lambda message: self.log.warning("[звук] %s", message),
                    on_started=on_started,
                )
                if finished and not cancel.is_set():
                    self.stats["spoken"] += 1
                    self.log.info("[озвучка] ✓ %s: %s", job_info.get("nick", ""), job_info.get("text", ""))
                    self._update_job(job_id, status="done")
                else:
                    self._update_job(job_id, status="skipped")
            except Exception as exc:  # noqa: BLE001
                self.stats["errors"] += 1
                self.log.error("[звук] ошибка воспроизведения: %s", exc)
                self._update_job(job_id, status="error", error=str(exc))
            finally:
                self._current_play_job = None
                self.publish_status()

    def skip(self, announce: bool = True) -> None:
        with self._jobs_lock:
            active_ids = [
                job_id
                for job_id, entry in self.jobs.items()
                if entry["status"] in ACTIVE_STATUSES
            ]
            for job_id in active_ids:
                event = self._cancel_events.get(job_id)
                if event is not None:
                    event.set()
        drained: list[str] = []
        for q in (self.gen_queue, self.play_queue):
            while True:
                try:
                    item = q.get_nowait()
                except queue.Empty:
                    break
                if item is None:
                    # вернуть sentinel не нужно: он означает остановку воркеров
                    continue
                drained.append(item.id if hasattr(item, "id") else item[0])
        for job_id in set(active_ids) | set(drained):
            with self._jobs_lock:
                entry = self.jobs.get(job_id)
                already_final = entry is not None and entry["status"] in TERMINAL_STATUSES
            if not already_final:
                self._update_job(job_id, status="skipped")
        if active_ids or drained:
            self.stats["skipped"] += len(set(active_ids) | set(drained))
            if announce:
                self.log.info("[бот] ⊘ пропуск: очередь очищена")
        self._current_play_job = None
        self._publish("overlay_skip", {})
        self.publish_jobs()
        self.publish_status()

    def overlay_played(self, job_id: str) -> None:
        with self._jobs_lock:
            entry = self.jobs.get(job_id)
            if entry is None or entry["status"] != "playing":
                return
        self.stats["spoken"] += 1
        self._update_job(job_id, status="done")
        if self._current_play_job == job_id:
            self._current_play_job = None
        self.publish_status()

    # ------------------------------------------------------------------ voice test

    def synthesize_test(self, voice: str, text: str, *, bypass_processing: bool = False) -> bytes:
        info = self.registry.resolve(voice)
        if info is None:
            raise ValueError(f"голос недоступен: {voice}")
        text = str(text or "").strip()
        if not text:
            raise ValueError("Пустой текст")
        if len(text) > 300:
            text = text[:300]
        synth_started = time.perf_counter()
        pcm = self.registry.synthesize_pcm(info.alias, text)
        synth_ms = (time.perf_counter() - synth_started) * 1000.0
        fx_started = time.perf_counter()
        pcm = self._process_audio(pcm, bypass=bypass_processing)
        fx_ms = (time.perf_counter() - fx_started) * 1000.0
        total_ms = synth_ms + fx_ms
        label = self._engine_label(info.engine)
        snippet = text if len(text) <= 60 else text[:58] + "…"
        suffix = " · без обработки" if bypass_processing else ""
        self.log.info(
            "[тест] %s «%s» → %s: синтез %d мс · обработка %d мс · всего %d мс%s",
            info.alias,
            snippet,
            label,
            int(round(synth_ms)),
            int(round(fx_ms)),
            int(round(total_ms)),
            suffix,
        )
        return pcm16_to_wav(pcm, OUTPUT_RATE)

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
        with self._jobs_lock:
            jobs = [dict(entry) for entry in self.jobs.values()]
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
