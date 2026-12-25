"""Ядро приложения: связывает Twitch, правила, TTS-очередь, звук и панель."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import __version__, paths, twitch_runner
from .config import Config, ConfigStore, public_config_dict
from .events import EventBus
from .hotkeys import hotkey_binding_error
from .logging_utils import RingLogHandler, make_logger
from .pipeline import ACTIVE_STATUSES, SKIP_REASON_MANUAL, TtsPipeline
from .providers_facade import ProviderFacade
from .secrets import load_or_create_api_token
from .tts.audio import list_output_devices
from .tts.audio_cache import AudioCache
from .tts.providers import CloudTtsStore
from .tts.registry import VoiceRegistry
from .twitch.auth import TokenStore
from .twitch.irc_first_msg import IrcFirstMsgClient
from .twitch_runner import TwitchRunner
from .updater import UpdateError, UpdateManager
from .usage import CharUsageStore
from .users import UserStore

# Реэкспорт констант сохранён для совместимости существующих импортов.
MAX_CHAT_QUEUE = twitch_runner.MAX_CHAT_QUEUE
REFRESH_KEEPALIVE_INTERVAL = twitch_runner.REFRESH_KEEPALIVE_INTERVAL
REFRESH_KEEPALIVE_AGE = twitch_runner.REFRESH_KEEPALIVE_AGE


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


class _RunnerProperty:
    """Свойство-делегат к атрибуту TwitchRunner (чтение и присваивание)."""

    def __init__(self, attr: str) -> None:
        self._attr = attr

    def __get__(self, instance: TTSService | None, owner: type[TTSService] | None = None) -> Any:
        if instance is None:
            return self
        return getattr(instance._twitch, self._attr)

    def __set__(self, instance: TTSService, value: Any) -> None:
        setattr(instance._twitch, self._attr, value)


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
        db_file = db_path or paths.DB_FILE
        self.users = UserStore(db_file)
        self.usage_store = CharUsageStore(db_file)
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
        self.audio_cache = AudioCache()
        self._providers = ProviderFacade(
            registry=self.registry,
            cloud_store=self.cloud_store,
            log=self.log,
            publish_status=self.publish_status,
            usage_store=self.usage_store,
            audio_cache=self.audio_cache,
        )
        self.token_store = TokenStore(tokens_path or paths.TOKENS_FILE)

        self.stats: dict[str, Any] = {
            "accepted": 0,
            "spoken": 0,
            "skipped": 0,
            "errors": 0,
            "started_at": time.time(),
        }
        self._twitch = TwitchRunner(
            store=self.store,
            token_store=self.token_store,
            log=self.log,
            stats=self.stats,
            auth_transport=auth_transport,
            bind_loop=self.bus.bind_loop,
            publish_status=self.publish_status,
            publish_auth=self.publish_auth,
            handle_chat_event=self.handle_chat_event,
            skip=self.skip,
            reset_chat_guards=self._reset_chat_guards,
            start_workers=self._start_workers,
            start_bot_callback=lambda: self.start_bot(),
            stop_bot_callback=lambda: self.stop_bot(),
            irc_client_factory=lambda *args, **kwargs: IrcFirstMsgClient(*args, **kwargs),
            on_broadcaster_id=self._on_broadcaster_id,
            handle_redemption_event=self.handle_channel_points_redemption,
        )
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
            usage_store=self.usage_store,
            audio_cache=self.audio_cache,
            on_redemption_status=self._on_redemption_status,
        )

        self._config_listeners: list[Callable[[Config, Config], None]] = []
        # Назначается desktop.py: показать/поднять окно приложения (для трея и второго запуска).
        self.on_show_window: Callable[[], bool] | None = None
        # Назначается desktop.py: штатно завершить приложение после установки обновления.
        self.on_quit_app: Callable[[], None] | None = None
        self.update_manager = update_manager or UpdateManager()
        self.update_manager.set_on_state(self._on_update_state)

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

    # ------------------------------------------------------------------ twitch compatibility

    _loop = _RunnerProperty("_loop")
    _twitch_task = _RunnerProperty("_twitch_task")
    _twitch_client = _RunnerProperty("_twitch_client")
    _oauth_flow = _RunnerProperty("_oauth_flow")
    _token_keepalive_task = _RunnerProperty("_token_keepalive_task")
    _auth_lock = _RunnerProperty("_auth_lock")
    _auth_lock_loop = _RunnerProperty("_auth_lock_loop")
    _auth_transport = _RunnerProperty("_auth_transport")
    first_msg_resolver = _RunnerProperty("first_msg_resolver")
    _chat_queue = _RunnerProperty("_chat_queue")
    _chat_consumer_task = _RunnerProperty("_chat_consumer_task")
    _irc_task = _RunnerProperty("_irc_task")
    bot_state = _RunnerProperty("bot_state")
    bot_message = _RunnerProperty("bot_message")
    _eventsub_state = _RunnerProperty("_eventsub_state")
    _eventsub_message = _RunnerProperty("_eventsub_message")
    _irc_state = _RunnerProperty("_irc_state")
    _irc_message = _RunnerProperty("_irc_message")
    _bot_running = _RunnerProperty("_bot_running")
    # Назначается desktop.py для обычного запуска с окном: не запускать бота,
    # пока не решён вопрос с доступным обновлением.
    defer_autostart_for_updates = _RunnerProperty("defer_autostart_for_updates")
    _autostart_waiting_for_update = _RunnerProperty("_autostart_waiting_for_update")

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
        return self._twitch._auth_serial_lock()

    async def startup(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.bus.bind_loop(self._loop)
        self._start_workers()
        self._twitch.start_token_keepalive()
        await self._auto_start()

    def start_local_warmup(self) -> None:
        """Запустить фоновый прогрев нужных локальных голосов после старта бота."""

        def _run() -> None:
            try:
                cfg = self.store.get()
                fallback = self.cloud_store.get().fallback_voice
                warmed = self.registry.warmup_local_voices(
                    cfg.default_voice,
                    fallback,
                    random_choice=bool(cfg.default_voice_random),
                )
                if warmed:
                    self.log.info(
                        "[озвучка] локальные голоса прогреты: %s", ", ".join(warmed)
                    )
            except Exception as exc:  # noqa: BLE001
                self.log.warning("[озвучка] прогрев локальных голосов не удался: %s", exc)

        threading.Thread(target=_run, name="tts-warmup", daemon=True).start()

    async def _unload_local_models(self) -> None:
        try:
            unloaded = await asyncio.to_thread(self.registry.unload_local_voices)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("[озвучка] не удалось выгрузить локальные модели: %s", exc)
            return
        if unloaded:
            self.log.info(
                "[озвучка] локальные модели выгружены: %s", ", ".join(unloaded)
            )

    async def shutdown(self) -> None:
        await self._stop_token_keepalive()
        await self._cancel_oauth()
        try:
            # Сначала штатно останавливаем бота и чистим очередь/задачи,
            # затем останавливаем воркеры и только потом закрываем ресурсы.
            await self.stop_bot()
        finally:
            self._stop_workers()
            try:
                self.registry.close()
            except Exception as exc:  # noqa: BLE001
                self.log.warning("[озвучка] не удалось закрыть HTTP-клиенты провайдеров: %s", exc)
            try:
                self.usage_store.close()
            except Exception:
                pass
            try:
                self.users.close()
            except Exception:
                pass

    async def _stop_token_keepalive(self) -> None:
        await self._twitch.stop_token_keepalive()

    async def _token_keepalive_loop(self) -> None:
        await self._twitch._token_keepalive_loop()

    def _start_workers(self) -> None:
        self._pipeline.start_workers()

    def _stop_workers(self) -> None:
        self._pipeline.stop_workers()

    async def _auto_start(self) -> None:
        await self._twitch.auto_start()

    def _release_deferred_autostart(self, reason: str) -> None:
        self._twitch.release_deferred_autostart(reason)

    def _resume_autostart_threadsafe(self) -> None:
        self._twitch._resume_autostart_threadsafe()

    async def _resume_autostart(self) -> None:
        await self._twitch._resume_autostart()

    # ------------------------------------------------------------------ bot state / auth

    def _set_bot_state(self, state: str, message: str) -> None:
        self._twitch._set_bot_state(state, message)

    async def start_bot(self) -> None:
        await self._twitch.start_bot()
        self.start_local_warmup()

    async def _run_twitch(self, cfg: Config) -> None:
        await self._twitch._run_twitch(cfg)

    async def _run_irc(self, token_manager: Any, channel: str) -> None:
        await self._twitch._run_irc(token_manager, channel)

    def _on_twitch_chat_event(self, event: dict[str, Any]) -> None:
        self._twitch._on_twitch_chat_event(event)

    async def _chat_consumer_loop(self, chat_queue: asyncio.Queue) -> None:
        await self._twitch._chat_consumer_loop(chat_queue)

    def _apply_component_state(self, source: str, state: str, message: str) -> None:
        self._twitch._apply_component_state(source, state, message)

    def _on_twitch_state(self, state: str, message: str) -> None:
        self._twitch._on_twitch_state(state, message)

    def _on_irc_state(self, state: str, message: str) -> None:
        self._twitch._on_irc_state(state, message)

    def _recompute_bot_state(self) -> None:
        self._twitch._recompute_bot_state()

    async def _stop_twitch_task(self) -> None:
        await self._twitch._stop_twitch_task()

    async def stop_bot(self) -> None:
        try:
            await self._twitch.stop_bot()
        finally:
            await self._unload_local_models()

    def auth_status(self) -> dict[str, Any]:
        return self._twitch.auth_status()

    async def refresh_token_if_due(self) -> bool:
        """Фоново продлить вход, если refresh-токен давно не обновлялся.

        Работает и при выключенном боте: приложение в трее остаётся запущенным
        и раз в несколько часов обновляет refresh-токен публичного клиента,
        сбрасывая его 30-дневный срок.
        """
        return await self._twitch.refresh_token_if_due()

    async def start_auth(self, groups: list[str] | None = None) -> dict[str, Any]:
        return await self._twitch.start_auth(groups=groups)

    async def cancel_auth(self) -> dict[str, Any]:
        return await self._twitch.cancel_auth()

    async def _cancel_oauth(self) -> None:
        await self._twitch._cancel_oauth()

    async def _on_oauth_finished(self, status: dict[str, Any]) -> None:
        await self._twitch._on_oauth_finished(status)

    async def logout(self) -> None:
        await self._twitch.logout()

    async def channel_point_rewards(self) -> list[dict[str, Any]]:
        return await self._twitch.list_custom_rewards()

    async def create_channel_point_reward(self, payload: dict[str, Any]) -> dict[str, Any]:
        reward = await self._twitch.create_custom_reward(payload)
        await self.apply_config(
            {
                "channel_points": {
                    "reward_id": reward["id"],
                    "reward_title": reward["title"],
                }
            }
        )
        rewards = await self._twitch.list_custom_rewards()
        return {"reward": reward, "rewards": rewards}

    async def delete_channel_point_reward(self, reward_id: str) -> dict[str, Any]:
        target = str(reward_id or "").strip()
        if not target:
            raise ValueError("Не указан ID награды.")
        self._twitch.require_manage_redemptions()
        rewards = await self._twitch.list_custom_rewards()
        reward = next((item for item in rewards if item.get("id") == target), None)
        if reward is None:
            raise ValueError("Награда не найдена — обновите список наград.")
        if not reward.get("is_manageable"):
            raise ValueError(
                "Эту награду создали вручную в Twitch — удалить её из приложения нельзя."
            )
        await self._twitch.delete_custom_reward(target)
        reset = self.store.get().channel_points.reward_id == target
        if reset:
            await self.apply_config(
                {
                    "channel_points": {
                        "enabled": False,
                        "reward_id": "",
                        "reward_title": "",
                    }
                }
            )
        remaining = await self._twitch.list_custom_rewards()
        return {"ok": True, "rewards": remaining, "selected_reset": reset}

    def _on_redemption_status(self, redemption_id: str, reward_id: str, status: str) -> None:
        self._twitch.schedule_redemption_status(redemption_id, reward_id, status)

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
        self._pipeline.refresh_emote_catalog_if_needed()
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
            self._twitch.invalidate_reward_cache()
            async with self._auth_serial_lock():
                self.publish_auth()
        old_cp = old.channel_points
        new_cp = new.channel_points
        channel_points_changed = (
            old_cp.enabled != new_cp.enabled
            or old_cp.reward_id != new_cp.reward_id
            or old_cp.reward_title != new_cp.reward_title
        )
        connection_changed = old.channel != new.channel or auth_changed or channel_points_changed
        if channel_points_changed and self._bot_running():
            self.log.info("[настройки] параметры наград Channel Points изменены — переподключаю EventSub")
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

    def update_cache(self, patch: dict[str, Any]) -> dict[str, Any]:
        return self._providers.update_cache(patch)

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

    def _on_broadcaster_id(self, broadcaster_id: str) -> None:
        self._pipeline.set_broadcaster_id(broadcaster_id)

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

    def handle_channel_points_redemption(self, event: dict[str, Any]) -> None:
        self._pipeline.handle_channel_points_redemption(event)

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
        self._twitch.request_emergency_stop(reason)

    async def _emergency_stop(self, reason: str) -> None:
        await self._twitch.emergency_stop(reason)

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

    def skip(self, announce: bool = True, reason: str = SKIP_REASON_MANUAL) -> None:
        self._pipeline.skip(announce=announce, reason=reason)

    def overlay_played(self, job_id: str) -> None:
        self._pipeline.overlay_played(job_id)

    # ------------------------------------------------------------------ audio control

    def audio_state(self) -> dict[str, Any]:
        return self._pipeline.audio_state()

    def set_audio_state(
        self, *, volume: int | None = None, muted: bool | None = None
    ) -> dict[str, Any]:
        before = self._pipeline.audio_state()
        after = self._pipeline.set_audio_state(volume=volume, muted=muted)
        if after["muted"] != before["muted"]:
            self.log.info("[звук] мут %s", "включён" if after["muted"] else "выключен")
        if after["volume"] != before["volume"]:
            self.log.info("[звук] громкость %d%%", after["volume"])
        if after != before:
            self._publish("overlay_volume", after)
            self.publish_status()
        return self.get_status()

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
        queue_info = self._pipeline.queue_status()
        audio_state = self._pipeline.audio_state()
        return {
            "version": __version__,
            "running": self._bot_running(),
            "bot_state": self.bot_state,
            "bot_message": self.bot_message,
            "channel": cfg.channel,
            "overlay_url": f"http://127.0.0.1:{cfg.server_port}/overlay",
            "dock_url": f"http://127.0.0.1:{cfg.server_port}/dock",
            "auth": {
                "authorized": auth["tokens"]["authorized"],
                "login": auth["tokens"]["login"],
                "flow_state": auth["flow"]["state"],
                "flow_message": auth["flow"]["message"],
            },
            "audio": {
                "output": cfg.audio.output,
                "device": cfg.audio.device,
                "volume": audio_state["volume"],
                "muted": audio_state["muted"],
            },
            "queue": {
                "generation": self.gen_queue.qsize(),
                "playback": self.play_queue.qsize(),
                "active": int(queue_info["active"]),
                "backlog_ms": int(queue_info["backlog_ms"]),
                "fast_chat_active": bool(queue_info["fast_chat_active"]),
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
