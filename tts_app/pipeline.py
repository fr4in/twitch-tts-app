"""Очереди, задания, воркеры и overlay-аудио TTS-пайплайна."""

from __future__ import annotations

import queue
import threading
import time
import uuid
from collections import OrderedDict, deque
from typing import Any, Callable

from .config import ConfigStore
from .models import TtsJob
from .rules import evaluate_message
from .tts.audio import play_pcm
from .tts.audio_fx import process_pcm
from .tts.audio_utils import OUTPUT_RATE, pcm16_to_wav
from .tts.providers import CloudTtsStore, VoiceUnavailableError
from .tts.registry import VoiceRegistry
from .twitch.chat import parse_chat_event
from .users import UserStore

ACTIVE_STATUSES = ("queued", "synthesizing", "ready", "playing")
TERMINAL_STATUSES = ("done", "skipped", "error")
MAX_HISTORY_JOBS = 120
MAX_OVERLAY_AUDIO = 40
OVERLAY_AUDIO_TTL = 900.0
FAST_CHAT_LOG_INTERVAL = 5.0
SYNTH_ERROR_WINDOW = 60.0
SYNTH_ERROR_LIMIT = 3
WORKER_JOIN_TIMEOUT = 2.0


class PipelineState:
    """Потокобезопасное состояние заданий и overlay-аудио."""

    def __init__(self) -> None:
        self._jobs_lock = threading.RLock()
        self.jobs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._cancel_events: dict[str, threading.Event] = {}
        self._timing_marks: dict[str, dict[str, Any]] = {}
        self.current_play_job: str | None = None
        self._overlay_lock = threading.Lock()
        self._overlay_audio: OrderedDict[str, tuple[bytes, float]] = OrderedDict()

    # ------------------------------------------------------------------ jobs

    def trim_jobs_locked(self) -> None:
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

    def add_job(self, job_id: str, entry: dict[str, Any], cancel_event: threading.Event) -> None:
        with self._jobs_lock:
            self.jobs[job_id] = entry
            self._cancel_events[job_id] = cancel_event
            self.trim_jobs_locked()

    def update_job(self, job_id: str, fields: dict[str, Any]) -> bool:
        with self._jobs_lock:
            entry = self.jobs.get(job_id)
            if entry is None:
                return False
            entry.update(fields)
            entry["updated_at"] = time.time()
            if entry["status"] in TERMINAL_STATUSES:
                self._cancel_events.pop(job_id, None)
                self._timing_marks.pop(job_id, None)
            return True

    def jobs_snapshot(self) -> list[dict[str, Any]]:
        with self._jobs_lock:
            return [dict(entry) for entry in self.jobs.values()]

    def job_public(self, job_id: str) -> dict[str, Any] | None:
        with self._jobs_lock:
            entry = self.jobs.get(job_id)
            return dict(entry) if entry else None

    def get_job_copy(self, job_id: str) -> dict[str, Any] | None:
        with self._jobs_lock:
            entry = self.jobs.get(job_id)
            return dict(entry) if entry else None

    def get_job_and_cancel(self, job_id: str) -> tuple[dict[str, Any] | None, threading.Event | None]:
        with self._jobs_lock:
            entry = self.jobs.get(job_id)
            cancel = self._cancel_events.get(job_id)
            return (dict(entry) if entry else None), cancel

    def is_terminal(self, job_id: str) -> bool:
        with self._jobs_lock:
            entry = self.jobs.get(job_id)
            return entry is None or entry["status"] in TERMINAL_STATUSES

    def is_playing(self, job_id: str) -> bool:
        with self._jobs_lock:
            entry = self.jobs.get(job_id)
            return bool(entry and entry["status"] == "playing")

    def record_first_sound(self, job_id: str, elapsed_ms: float) -> bool:
        with self._jobs_lock:
            entry = self.jobs.get(job_id)
            if entry is None:
                return False
            timings = dict(entry.get("timings") or {})
            if not timings or "first_sound_ms" in timings:
                return False
            minimum = float(timings.get("total_ms", 0))
            timings["first_sound_ms"] = max(0, int(round(max(elapsed_ms, minimum))))
            entry["timings"] = timings
            entry["updated_at"] = time.time()
            return True

    def mark_overlay_started(self, job_id: str, now: float) -> float | None:
        with self._jobs_lock:
            entry = self.jobs.get(job_id)
            if entry is None or entry.get("status") != "playing":
                return None
            created_at = float(entry.get("created_at") or now)
            if not entry.get("play_started_at"):
                entry["play_started_at"] = now
                entry["updated_at"] = now
            return created_at

    def set_timing_marks(self, job_id: str, marks: dict[str, Any]) -> None:
        with self._jobs_lock:
            self._timing_marks[job_id] = dict(marks)

    def pop_timing_marks_and_entry(self, job_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        with self._jobs_lock:
            marks = self._timing_marks.pop(job_id, None) or {}
            entry = dict(self.jobs.get(job_id) or {})
            return marks, entry

    def cancel_all_events(self) -> None:
        with self._jobs_lock:
            for event in self._cancel_events.values():
                event.set()

    def cancel_active_events(self) -> list[str]:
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
        return active_ids

    # ------------------------------------------------------------------ overlay audio

    def store_overlay_audio(self, job_id: str, wav: bytes, now: float | None = None) -> None:
        now = time.time() if now is None else float(now)
        with self._overlay_lock:
            self._overlay_audio[job_id] = (wav, now)
            self._overlay_audio.move_to_end(job_id)
            while len(self._overlay_audio) > MAX_OVERLAY_AUDIO:
                self._overlay_audio.popitem(last=False)
            for key in list(self._overlay_audio.keys()):
                _, ts = self._overlay_audio[key]
                if now - ts > OVERLAY_AUDIO_TTL:
                    self._overlay_audio.pop(key, None)

    def get_overlay_audio(self, job_id: str, now: float | None = None) -> bytes | None:
        now = time.time() if now is None else float(now)
        with self._overlay_lock:
            item = self._overlay_audio.get(job_id)
            if item is None:
                return None
            wav, ts = item
            if now - ts > OVERLAY_AUDIO_TTL:
                self._overlay_audio.pop(job_id, None)
                return None
            return wav


class TtsPipeline:
    """Чат-очередь, генерация, воспроизведение, overlay-аудио и тест голоса."""

    def __init__(
        self,
        *,
        store: ConfigStore,
        registry: VoiceRegistry,
        cloud_store: CloudTtsStore,
        users: UserStore,
        log: Any,
        stats: dict[str, Any],
        publish: Callable[[str, Any], None],
        publish_status: Callable[[], None],
        publish_jobs: Callable[[], None],
        on_emergency_stop: Callable[[str], None],
    ) -> None:
        self.store = store
        self.registry = registry
        self.cloud_store = cloud_store
        self.users = users
        self.log = log
        self.stats = stats
        self._publish = publish
        self._publish_status = publish_status
        self._publish_jobs = publish_jobs
        self._on_emergency_stop = on_emergency_stop

        self.state = PipelineState()
        self.gen_queue: queue.Queue = queue.Queue()
        self.play_queue: queue.Queue = queue.Queue()
        self._workers_stop = threading.Event()
        self._workers_started = False
        self._workers_lock = threading.Lock()
        self._worker_threads: list[threading.Thread] = []
        self.last_used: dict[str, float] = {}
        self._recent_messages: OrderedDict[str, bool] = OrderedDict()
        self._fast_chat_times: deque[float] = deque()
        self._fast_chat_skips = 0
        self._fast_chat_last_log_at = 0.0
        self._last_voiced_at: float | None = None
        self._synthesis_lock = threading.Lock()
        self._synthesis_error_times: deque[float] = deque()
        self._emergency_stop_scheduled = False

    # ------------------------------------------------------------------ workers

    def _join_worker_threads(self, threads: list[threading.Thread]) -> list[threading.Thread]:
        deadline = time.monotonic() + WORKER_JOIN_TIMEOUT
        alive: list[threading.Thread] = []
        for thread in threads:
            if thread is threading.current_thread():
                continue
            if not thread.is_alive():
                continue
            remaining = max(0.0, deadline - time.monotonic())
            thread.join(timeout=remaining)
            if thread.is_alive():
                self.log.warning(
                    "[озвучка] поток %s не завершился за %.1f с",
                    thread.name,
                    WORKER_JOIN_TIMEOUT,
                )
                alive.append(thread)
        return alive

    def start_workers(self) -> None:
        with self._workers_lock:
            if self._workers_started:
                return
            if self._worker_threads:
                self._join_worker_threads(self._worker_threads)
                self._worker_threads = []
            stop_event = threading.Event()
            self._workers_stop = stop_event
            self._workers_started = True
            generation_thread = threading.Thread(
                target=self._generation_loop,
                name="tts-generation",
                daemon=True,
            )
            playback_thread = threading.Thread(
                target=self._playback_loop,
                name="tts-playback",
                daemon=True,
            )
            self._worker_threads = [generation_thread, playback_thread]
            generation_thread.start()
            playback_thread.start()

    def stop_workers(self) -> None:
        with self._workers_lock:
            threads = list(self._worker_threads)
            if not self._workers_started and not any(thread.is_alive() for thread in threads):
                self._worker_threads = []
                return
            self._workers_started = False
            self._workers_stop.set()
            self.state.cancel_all_events()
            self.gen_queue.put(None)
            self.play_queue.put(None)
            self._worker_threads = self._join_worker_threads(threads)

    # ------------------------------------------------------------------ chat pipeline

    def reset_chat_guards(self) -> None:
        self._fast_chat_times.clear()
        self._fast_chat_skips = 0
        self._fast_chat_last_log_at = 0.0
        self._last_voiced_at = None
        with self._synthesis_lock:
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
            self._publish_status()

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
                self._publish_status()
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
        self.state.add_job(job_id, entry, cancel_event)
        self.stats["accepted"] += 1
        self.gen_queue.put(job)
        self._publish_jobs()
        self._publish_status()

    def _update_job(self, job_id: str, **fields: Any) -> None:
        if self.state.update_job(job_id, fields):
            self._publish_jobs()

    def jobs_snapshot(self) -> list[dict[str, Any]]:
        return self.state.jobs_snapshot()

    # ------------------------------------------------------------------ audio processing / helpers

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
        if self.state.record_first_sound(job_id, elapsed_ms):
            self._publish_jobs()

    def overlay_started(self, job_id: str) -> None:
        """Overlay сообщил, что реально начал воспроизводить фразу."""
        now = time.time()
        created_at = self.state.mark_overlay_started(job_id, now)
        if created_at is None:
            return
        self._record_first_sound(job_id, (now - created_at) * 1000.0)
        self._publish_status()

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
        with self._synthesis_lock:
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
        # Узкий callback вне lock: сам TTSService решает, как запланировать остановку бота.
        self._on_emergency_stop(reason)

    # ------------------------------------------------------------------ workers

    def _generation_loop(self) -> None:
        stop = self._workers_stop
        while not stop.is_set():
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
                    self._publish_status()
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
                    self._publish_status()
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
            self.state.set_timing_marks(
                job.id,
                {
                    "queue_ms": max(0.0, (gen_started - job.created_at) * 1000.0),
                    "synth_ms": max(0.0, synth_ms),
                    "fx_ms": max(0.0, fx_ms),
                    "ready_at": time.time(),
                    "engine": engine,
                },
            )
            self._update_job(job.id, status="ready", **fallback_fields)
            self.play_queue.put((job.id, pcm))

    def _store_overlay_audio(self, job_id: str, wav: bytes) -> None:
        self.state.store_overlay_audio(job_id, wav)

    def get_overlay_audio(self, job_id: str) -> bytes | None:
        return self.state.get_overlay_audio(job_id)

    def _job_public(self, job_id: str) -> dict[str, Any] | None:
        return self.state.job_public(job_id)

    def _playback_loop(self) -> None:
        stop = self._workers_stop
        while not stop.is_set():
            try:
                item = self.play_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                break
            job_id, pcm = item
            entry, cancel = self.state.get_job_and_cancel(job_id)
            if entry is None or cancel is None or cancel.is_set():
                if entry is not None:
                    self._update_job(job_id, status="skipped")
                continue
            cfg = self.store.get()
            dispatch_at = time.time()
            marks, job_entry = self.state.pop_timing_marks_and_entry(job_id)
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
                self.state.current_play_job = job_id
                self._publish(
                    "overlay_play",
                    {"id": job_id, "url": f"/api/overlay/audio/{job_id}"},
                )
                if timings:
                    self._announce_latency(job_entry, engine, timings)
                self._publish_status()
                continue

            self._update_job(job_id, status="playing", **playback_fields, **timing_fields)
            self.state.current_play_job = job_id
            if timings:
                self._announce_latency(job_entry, engine, timings)
            self._publish_status()
            job_info = self._job_public(job_id) or job_entry

            def on_started() -> None:
                now = time.time()
                self._update_job(job_id, play_started_at=now)
                created_at = float(job_info.get("created_at") or now)
                self._record_first_sound(job_id, (now - created_at) * 1000.0)
                self._publish_status()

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
                self.state.current_play_job = None
                self._publish_status()

    def skip(self, announce: bool = True) -> None:
        active_ids = self.state.cancel_active_events()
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
            if not self.state.is_terminal(job_id):
                self.state.update_job(job_id, {"status": "skipped"})
        if active_ids or drained:
            self.stats["skipped"] += len(set(active_ids) | set(drained))
            if announce:
                self.log.info("[бот] ⊘ пропуск: очередь очищена")
        self.state.current_play_job = None
        self._publish("overlay_skip", {})
        self._publish_jobs()
        self._publish_status()

    def overlay_played(self, job_id: str) -> None:
        if not self.state.is_playing(job_id):
            return
        self.stats["spoken"] += 1
        self._update_job(job_id, status="done")
        if self.state.current_play_job == job_id:
            self.state.current_play_job = None
        self._publish_status()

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
