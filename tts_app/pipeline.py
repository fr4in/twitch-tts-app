"""Очереди, задания, воркеры и overlay-аудио TTS-пайплайна."""

from __future__ import annotations

import queue
import threading
import time
import uuid
from collections import OrderedDict, deque
from typing import Any, Callable

from .chat_filters import ChatFilterState, clean_invisible
from .config import ConfigStore
from .emote_catalog import EmoteCatalog
from .models import ChatMessage, Decision, TtsJob
from .rules import effective_level, evaluate_message
from .text_norm import normalize_for_tts
from .tts.audio import play_pcm
from .tts.audio_cache import AudioCache
from .tts.audio_fx import process_pcm
from .tts.audio_utils import OUTPUT_RATE, pcm16_to_wav
from .tts.providers import CloudTtsStore, VoiceUnavailableError
from .tts.registry import VoiceRegistry
from .twitch.chat import parse_chat_event
from .usage import CharUsageStore
from .users import UserStore

ACTIVE_STATUSES = ("queued", "synthesizing", "ready", "playing")
TERMINAL_STATUSES = ("done", "skipped", "error")
MAX_HISTORY_JOBS = 120
MAX_RECENT_REDEMPTIONS = 2000
MAX_OVERLAY_AUDIO = 40
OVERLAY_AUDIO_TTL = 900.0
FAST_CHAT_LOG_INTERVAL = 5.0
SYNTH_ERROR_WINDOW = 60.0
SYNTH_ERROR_LIMIT = 3
WORKER_JOIN_TIMEOUT = 2.0
ESTIMATED_SPEECH_MS_PER_CHAR = 90.0
MIN_ESTIMATED_SPEECH_MS = 1000.0
MAX_ESTIMATED_SPEECH_MS = 15000.0
ESTIMATED_SYNTH_MS = 800.0
STALE_GRACE_MS = 2000.0
SKIP_REASON_MANUAL = "Пропуск вручную"
SKIP_REASON_BOT_STOPPED = "Бот остановлен"
SKIP_REASON_EMERGENCY_STOP = "Аварийная остановка"
SKIP_REASON_CANCELLED = "Отменено"
SKIP_REASON_EMPTY_AUDIO = "Синтез не дал звука"
SKIP_REASON_PLAYBACK_INTERRUPTED = "Воспроизведение прервано"
LOCAL_MODEL_IDLE_UNLOAD_SEC = 10 * 60.0
LOCAL_MODEL_IDLE_CHECK_SEC = 60.0


def _estimate_speech_ms(text: str) -> float:
    estimated = len(text or "") * ESTIMATED_SPEECH_MS_PER_CHAR
    return float(max(MIN_ESTIMATED_SPEECH_MS, min(MAX_ESTIMATED_SPEECH_MS, estimated)))


class _ThrottledLog:
    """Счётчик событий с ограничением частоты записи в лог."""

    def __init__(self, interval: float = FAST_CHAT_LOG_INTERVAL) -> None:
        self.interval = float(interval)
        self.count = 0
        self.last_at = 0.0

    def reset(self) -> None:
        self.count = 0
        self.last_at = 0.0

    def hit(self, event_time: float) -> int | None:
        self.count += 1
        if self.last_at <= 0.0 or event_time - self.last_at >= self.interval:
            count = self.count
            self.last_at = event_time
            self.count = 0
            return count
        return None


def _stale_skip_reason(
    entry: dict[str, Any], cfg: Any, now: float, *, ready_at: float | None = None
) -> str | None:
    """Пропускать только залежавшееся в очереди воспроизведения, не медленный синтез."""
    fast = cfg.fast_chat
    if not fast.enabled:
        return None
    limit_ms = float(fast.max_backlog_sec or 0.0) * 1000.0
    if limit_ms <= 0:
        return None
    wait_start = ready_at if ready_at is not None else entry.get("ready_at")
    if wait_start is None:
        return None
    wait_ms = max(0.0, (now - float(wait_start)) * 1000.0)
    if wait_ms > limit_ms + STALE_GRACE_MS:
        return f"Устарело: ожидание {wait_ms / 1000.0:.1f} с"
    return None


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
            if entry.get("status") in TERMINAL_STATUSES:
                self._cancel_events.pop(job_id, None)
                self._timing_marks.pop(job_id, None)
            else:
                self._cancel_events[job_id] = cancel_event
            self.trim_jobs_locked()

    def mark_skipped(
        self, job_id: str, reason: str, *, only_active: bool = True
    ) -> bool:
        with self._jobs_lock:
            entry = self.jobs.get(job_id)
            if entry is None:
                return False
            if only_active and entry.get("status") not in ACTIVE_STATUSES:
                return False
            entry["status"] = "skipped"
            entry["skip_reason"] = reason
            entry["updated_at"] = time.time()
            self._cancel_events.pop(job_id, None)
            self._timing_marks.pop(job_id, None)
            return True

    def active_count(self) -> int:
        with self._jobs_lock:
            return sum(
                1 for entry in self.jobs.values() if entry.get("status") in ACTIVE_STATUSES
            )

    def estimated_backlog_ms(self, now: float | None = None) -> float:
        """Оценка времени до старта новой фразы: текущая + готовые + очередь генерации."""
        now = time.time() if now is None else float(now)
        with self._jobs_lock:
            entries = list(self.jobs.values())
            total = 0.0
            for entry in entries:
                status = entry.get("status")
                if status == "playing":
                    duration = max(0.0, float(entry.get("duration_ms") or 0.0))
                    started = entry.get("play_started_at")
                    if started is not None:
                        elapsed = max(0.0, (now - float(started)) * 1000.0)
                        total += max(0.0, duration - elapsed)
                    else:
                        total += duration
                elif status == "ready":
                    total += max(0.0, float(entry.get("duration_ms") or 0.0))
                elif status in ("queued", "synthesizing"):
                    text = str(entry.get("speak_text") or entry.get("text") or "")
                    total += _estimate_speech_ms(text) + ESTIMATED_SYNTH_MS
            return total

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
        usage_store: CharUsageStore | None = None,
        audio_cache: AudioCache | None = None,
        on_redemption_status: Callable[[str, str, str], None] | None = None,
    ) -> None:
        self.store = store
        self.registry = registry
        self.cloud_store = cloud_store
        self.users = users
        self.usage_store = usage_store
        self.audio_cache = audio_cache
        self.log = log
        self.stats = stats
        self._publish = publish
        self._publish_status = publish_status
        self._publish_jobs = publish_jobs
        self._on_emergency_stop = on_emergency_stop
        self._on_redemption_status = on_redemption_status

        self.state = PipelineState()
        self.gen_queue: queue.Queue = queue.Queue()
        self.play_queue: queue.Queue = queue.Queue()
        self._workers_stop = threading.Event()
        self._workers_started = False
        self._workers_lock = threading.Lock()
        self._worker_threads: list[threading.Thread] = []
        self.last_used: dict[str, float] = {}
        self._recent_messages: OrderedDict[str, bool] = OrderedDict()
        self._recent_redemptions: OrderedDict[str, bool] = OrderedDict()
        self._redemption_lock = threading.Lock()
        self._pending_redemptions: dict[str, tuple[str, str]] = {}
        self._chat_lock = threading.Lock()
        self._fast_chat_times: deque[float] = deque()
        self._fast_chat_log = _ThrottledLog()
        self._permission_log = _ThrottledLog()
        self._blocked_log = _ThrottledLog()
        self._filter_log = _ThrottledLog()
        self._blocked_skip_last_nick = ""
        self._filter_last_reason = ""
        self._filter_last_detail = ""
        self._chat_filter_state = ChatFilterState()
        self.emote_catalog = EmoteCatalog(log=log)
        self._last_voiced_at: float | None = None
        self._synthesis_lock = threading.Lock()
        self._synthesis_error_times: deque[float] = deque()
        self._emergency_stop_scheduled = False
        self._next_local_idle_check = 0.0
        self._audio_lock = threading.Lock()
        self._audio_volume = 100
        self._audio_muted = False

    @property
    def _fast_chat_skips(self) -> int:
        return self._fast_chat_log.count

    @_fast_chat_skips.setter
    def _fast_chat_skips(self, value: int) -> None:
        self._fast_chat_log.count = int(value)

    @property
    def _fast_chat_last_log_at(self) -> float:
        return self._fast_chat_log.last_at

    @_fast_chat_last_log_at.setter
    def _fast_chat_last_log_at(self, value: float) -> None:
        self._fast_chat_log.last_at = float(value)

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
        with self._chat_lock:
            self._fast_chat_times.clear()
        self._fast_chat_log.reset()
        self._permission_log.reset()
        self._blocked_log.reset()
        self._filter_log.reset()
        self._blocked_skip_last_nick = ""
        self._filter_last_reason = ""
        self._filter_last_detail = ""
        self._chat_filter_state.reset()
        self._last_voiced_at = None
        with self._synthesis_lock:
            self._synthesis_error_times.clear()
            self._emergency_stop_scheduled = False

    def set_broadcaster_id(self, broadcaster_id: str) -> None:
        self.emote_catalog.set_broadcaster_id(broadcaster_id)
        self.refresh_emote_catalog_if_needed()

    def refresh_emote_catalog_if_needed(self) -> None:
        filters = self.store.get().chat_filters
        if filters.strip_emotes and filters.third_party_emote_sets:
            self.emote_catalog.ensure_refresh()

    def _log_blocked_skip(self, nick: str, event_time: float) -> None:
        self._blocked_skip_last_nick = str(nick or "")
        count = self._blocked_log.hit(event_time)
        if count is not None:
            self.log.info(
                "[бот] запрет озвучки: пропущено %d (последний: %s)",
                count,
                self._blocked_skip_last_nick or "—",
            )

    def _log_filter_skip(self, reason: str, detail: str, event_time: float) -> None:
        self._filter_last_reason = reason
        self._filter_last_detail = " ".join(clean_invisible(detail).split())[:160]
        count = self._filter_log.hit(event_time)
        if count is not None:
            suffix = f" — «{self._filter_last_detail}»" if self._filter_last_detail else ""
            self.log.info(
                "[бот] фильтр сообщений: пропущено %d (последняя причина: %s%s)",
                count,
                self._filter_last_reason,
                suffix,
            )

    def _skip_fast_message(self, event_time: float) -> None:
        self.stats["skipped"] += 1
        count = self._fast_chat_log.hit(event_time)
        if count is not None:
            self.log.info(
                "[бот] чат слишком быстрый: пропущено %d сообщений", count
            )
            self._publish_status()

    def _log_permission_skip(self, event_time: float) -> None:
        count = self._permission_log.hit(event_time)
        if count is not None:
            self.log.info(
                "[бот] нет доступа (роль не включена в настройках): пропущено %d сообщений",
                count,
            )

    def _record_skipped_job(
        self,
        msg: ChatMessage,
        decision: Decision | None,
        event_time: float,
        reason: str,
        *,
        user_entry: Any = None,
        source: str = "chat",
    ) -> str:
        job_id = msg.message_id or uuid.uuid4().hex[:12]
        text = (
            decision.tts_text
            if decision is not None and decision.tts_text
            else clean_invisible(msg.text)
        )
        speak_text = (
            decision.speak_text
            if decision is not None and decision.speak_text
            else text
        )
        level = (
            decision.level
            if decision is not None and decision.level
            else effective_level(msg, user_entry)
        )
        entry = {
            "id": job_id,
            "message_id": msg.message_id,
            "nick": msg.nick,
            "display_name": msg.display_name,
            "level": level,
            "voice": decision.voice if decision is not None else "",
            "source": source,
            "text": text,
            "speak_text": speak_text,
            "status": "skipped",
            "skip_reason": reason,
            "text_segments": list(decision.text_segments) if decision is not None else [],
            "error": None,
            "engine": None,
            "timings": None,
            "created_at": event_time,
            "updated_at": event_time,
        }
        self.state.add_job(job_id, entry, threading.Event())
        return job_id

    def _skip_job(self, job_id: str, reason: str, *, publish: bool = True) -> bool:
        changed = self.state.mark_skipped(job_id, reason)
        if changed:
            self._finish_redemption(job_id, "CANCELED")
            if publish:
                self._publish_jobs()
        return changed

    def queue_status(self, now: float | None = None) -> dict[str, Any]:
        """Состояние очереди для пассивного индикатора (без всплывающих тостов)."""
        now = time.time() if now is None else float(now)
        fast_cfg = self.store.get().fast_chat
        fast_active = False
        if fast_cfg.enabled:
            cutoff = now - float(fast_cfg.window_sec)
            with self._chat_lock:
                times = list(self._fast_chat_times)
            fast_active = (
                sum(1 for stamp in times if stamp >= cutoff) > fast_cfg.threshold
            )
        backlog_ms = int(round(self.state.estimated_backlog_ms(now)))
        return {
            "active": self.state.active_count(),
            "backlog_ms": max(0, backlog_ms),
            "fast_chat_active": fast_active,
        }

    def _handle_rejected_decision(
        self,
        msg: ChatMessage,
        decision: Decision,
        cfg: Any,
        user_entry: Any,
        event_time: float,
    ) -> None:
        if decision.reason == "blocked":
            reason = decision.reason_text or "Озвучка запрещена"
            self.stats["skipped"] += 1
            self._record_skipped_job(
                msg, decision, event_time, reason, user_entry=user_entry
            )
            self._log_blocked_skip(msg.nick, event_time)
            self._publish_jobs()
            self._publish_status()
            return
        if decision.reason == "chat_filter":
            reason = decision.reason_text or "Фильтр сообщения"
            self.stats["skipped"] += 1
            self._record_skipped_job(
                msg, decision, event_time, reason, user_entry=user_entry
            )
            self._log_filter_skip(reason, msg.text, event_time)
            self._publish_jobs()
            self._publish_status()
            return
        if cfg.all_messages.enabled and decision.reason in ("cooldown", "no_permission"):
            reason = decision.reason_text or (
                "Кулдаун" if decision.reason == "cooldown" else "Нет доступа"
            )
            self.stats["skipped"] += 1
            self._record_skipped_job(
                msg, decision, event_time, reason, user_entry=user_entry
            )
            if decision.reason == "no_permission":
                self._log_permission_skip(event_time)
            self._publish_jobs()
            self._publish_status()

    def handle_chat_event(
        self,
        event: dict[str, Any],
        *,
        first_msg: bool = False,
        received_at: float | None = None,
    ) -> None:
        cfg = self.store.get()
        # Twitch дублирует кастомную награду с вводом текста ещё и как
        # channel.chat.message с channel_points_custom_reward_id. Озвучиваем
        # только событие редимпа, иначе один ввод создаёт две записи.
        if isinstance(event, dict):
            chat_reward_id = str(event.get("channel_points_custom_reward_id") or "").strip()
            selected_reward_id = str(cfg.channel_points.reward_id or "").strip()
            if chat_reward_id and selected_reward_id and chat_reward_id == selected_reward_id:
                return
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
        filters = cfg.chat_filters
        emote_codes: frozenset[str] = frozenset()
        if filters.strip_emotes and filters.third_party_emote_sets:
            self.refresh_emote_catalog_if_needed()
            emote_codes = self.emote_catalog.codes()
        decision = evaluate_message(
            msg,
            cfg,
            user_entry,
            self.registry.available_aliases(),
            self.last_used,
            time.time(),
            filter_state=self._chat_filter_state,
            emote_codes=emote_codes,
        )
        for line in decision.log_lines:
            self.log.info(line)
        event_time = float(received_at) if received_at is not None else time.time()
        if not decision.accepted:
            self._handle_rejected_decision(
                msg, decision, cfg, user_entry, event_time
            )
            return

        effective_limit = cfg.max_queue
        fast_mode = False
        fast_cfg = cfg.fast_chat
        if fast_cfg.enabled:
            with self._chat_lock:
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
                    self._record_skipped_job(
                        msg,
                        decision,
                        event_time,
                        f"Быстрый чат: пауза {pause:g} с",
                        user_entry=user_entry,
                    )
                    self._publish_jobs()
                    self._publish_status()
                    return
            max_backlog_sec = float(fast_cfg.max_backlog_sec or 0.0)
            if max_backlog_sec > 0:
                backlog_ms = self.state.estimated_backlog_ms()
                if backlog_ms > max_backlog_sec * 1000.0:
                    self._skip_fast_message(event_time)
                    self._record_skipped_job(
                        msg,
                        decision,
                        event_time,
                        f"Быстрый чат: отставание {backlog_ms / 1000.0:.1f} с",
                        user_entry=user_entry,
                    )
                    self._publish_jobs()
                    self._publish_status()
                    return
        elif self._fast_chat_times:
            with self._chat_lock:
                self._fast_chat_times.clear()

        pending = self.state.active_count()
        if pending >= effective_limit:
            if fast_mode:
                self._skip_fast_message(event_time)
                self._record_skipped_job(
                    msg,
                    decision,
                    event_time,
                    f"Быстрый чат: очередь заполнена ({effective_limit})",
                    user_entry=user_entry,
                )
            else:
                self.stats["skipped"] += 1
                self.log.info(
                    "[бот] %s: очередь переполнена (%d), сообщение пропущено",
                    msg.nick,
                    effective_limit,
                )
                self._record_skipped_job(
                    msg,
                    decision,
                    event_time,
                    f"Очередь переполнена ({effective_limit})",
                    user_entry=user_entry,
                )
            self._publish_jobs()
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
            "text_segments": list(decision.text_segments),
            "status": "queued",
            "skip_reason": None,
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

    def _notify_redemption_status(
        self,
        redemption_id: str,
        reward_id: str,
        status: str,
    ) -> None:
        callback = self._on_redemption_status
        if callback is None:
            return
        try:
            callback(redemption_id, reward_id, status)
        except Exception as exc:  # noqa: BLE001
            self.log.warning(
                "[баллы] не удалось запланировать обновление статуса заявки %s: %s",
                redemption_id,
                exc,
            )

    def _finish_redemption(self, job_id: str, status: str) -> None:
        with self._redemption_lock:
            pending = self._pending_redemptions.pop(job_id, None)
        if pending is not None:
            self._notify_redemption_status(pending[0], pending[1], status)

    def handle_channel_points_redemption(self, event: dict[str, Any]) -> None:
        """Озвучить текст из награды Channel Points (Channel Points — платная награда зрителя)."""
        if not isinstance(event, dict):
            return
        cfg = self.store.get()
        if not cfg.channel_points.enabled:
            return
        reward = event.get("reward") if isinstance(event.get("reward"), dict) else {}
        configured_reward = str(cfg.channel_points.reward_id or "").strip()
        reward_id = str(reward.get("id") or "").strip()
        if not configured_reward or not reward_id or reward_id != configured_reward:
            return
        status = str(event.get("status") or "").strip().lower()
        if status and status != "unfulfilled":
            return
        redemption_id = str(event.get("id") or "").strip()
        if not redemption_id:
            return
        if redemption_id in self._recent_redemptions:
            return
        self._recent_redemptions[redemption_id] = True
        while len(self._recent_redemptions) > MAX_RECENT_REDEMPTIONS:
            self._recent_redemptions.popitem(last=False)

        nick = str(event.get("user_login") or "").strip().lower()
        if not nick:
            return
        display_name = str(event.get("user_name") or nick)
        text = str(event.get("user_input") or "")
        reward_title = str(reward.get("title") or cfg.channel_points.reward_title or "награда")
        if not text.strip():
            self._notify_redemption_status(redemption_id, reward_id, "CANCELED")
            self.log.info(
                "[баллы] %s: пустой текст награды «%s» — пропущено",
                nick,
                reward_title,
            )
            return
        event_time = time.time()
        self.users.mark_chatter_seen(nick)
        msg = ChatMessage(
            message_id=f"redemption-{redemption_id}",
            nick=nick,
            display_name=display_name,
            text=text,
        )
        user_entry = self.users.get_user(nick)
        filters = cfg.chat_filters
        emote_codes: frozenset[str] = frozenset()
        if filters.strip_emotes and filters.third_party_emote_sets:
            self.refresh_emote_catalog_if_needed()
            emote_codes = self.emote_catalog.codes()
        decision = evaluate_message(
            msg,
            cfg,
            user_entry,
            self.registry.available_aliases(),
            self.last_used,
            event_time,
            filter_state=self._chat_filter_state,
            emote_codes=emote_codes,
            channel_points=True,
        )
        for line in decision.log_lines:
            self.log.info(line)
        if not decision.accepted:
            reason = decision.reason_text or (
                "Пустой текст награды" if decision.reason == "empty" else "Награда пропущена"
            )
            self.stats["skipped"] += 1
            self._notify_redemption_status(redemption_id, reward_id, "CANCELED")
            self.log.info(
                "[баллы] %s: награда «%s» пропущена — %s",
                nick,
                reward_title,
                reason,
            )
            self._record_skipped_job(
                msg,
                decision,
                event_time,
                f"Награда: {reason}",
                user_entry=user_entry,
                source="channel_points",
            )
            self._publish_jobs()
            self._publish_status()
            return

        effective_limit = cfg.max_queue
        pending = self.state.active_count()
        if pending >= effective_limit:
            self.stats["skipped"] += 1
            message = f"Очередь переполнена ({effective_limit})"
            self._notify_redemption_status(redemption_id, reward_id, "CANCELED")
            self.log.info(
                "[баллы] %s: %s — награда «%s» пропущена",
                nick,
                message.lower(),
                reward_title,
            )
            self._record_skipped_job(
                msg,
                decision,
                event_time,
                message,
                user_entry=user_entry,
                source="channel_points",
            )
            self._publish_jobs()
            self._publish_status()
            return

        job_id = msg.message_id
        cancel_event = threading.Event()
        job = TtsJob(
            id=job_id,
            message_id=msg.message_id,
            nick=msg.nick,
            display_name=msg.display_name,
            level=decision.level,
            voice=decision.voice,
            text=decision.speak_text,
            created_at=event_time,
            cancel_event=cancel_event,
        )
        entry = {
            "id": job_id,
            "message_id": msg.message_id,
            "nick": msg.nick,
            "display_name": msg.display_name,
            "level": decision.level,
            "voice": decision.voice,
            "source": "channel_points",
            "text": decision.tts_text,
            "speak_text": decision.speak_text,
            "text_segments": list(decision.text_segments),
            "status": "queued",
            "skip_reason": None,
            "error": None,
            "engine": None,
            "timings": None,
            "created_at": event_time,
            "updated_at": event_time,
        }
        self.state.add_job(job_id, entry, cancel_event)
        with self._redemption_lock:
            self._pending_redemptions[job_id] = (redemption_id, reward_id)
        self.stats["accepted"] += 1
        self.gen_queue.put(job)
        self._publish_jobs()
        self._publish_status()

    def _update_job(self, job_id: str, **fields: Any) -> None:
        if self.state.update_job(job_id, fields):
            status = fields.get("status")
            if status == "done":
                self._finish_redemption(job_id, "FULFILLED")
            elif status == "error":
                self._finish_redemption(job_id, "CANCELED")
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
        warn_cfg = self.store.get().latency
        synth_ms = float(timings.get("synth_ms", 0) or 0)
        slow_synth = bool(warn_cfg.warn_enabled and synth_ms >= warn_cfg.warn_ms)
        if slow_synth:
            self.log.warning("%s (медленный синтез, порог %d мс)", line, warn_cfg.warn_ms)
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
                "slow_synth": slow_synth,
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
        """Локальный или Edge-голос для резерва, если отказал облачный синтез."""
        settings = self.cloud_store.get()
        if not settings.fallback_to_local:
            return None
        if not self.registry.is_cloud_alias(voice):
            return None
        preferred = settings.fallback_voice or self.store.get().default_voice
        return self._resolve_free_fallback(preferred)

    def _resolve_free_fallback(self, preferred: str) -> str | None:
        """Выбрать бесплатный голос (локальный или Edge) для резерва."""
        info = self.registry.resolve(preferred)
        if info is not None and info.engine in ("supertonic", "piper", "edge"):
            return info.alias
        local = self.registry.choose_fallback_voice(self.store.get().default_voice)
        if local:
            return local
        edge = self.registry.providers.get("edge")
        if edge is not None and edge.is_configured():
            entries = edge.catalog_entries()
            if entries:
                return entries[0][0]
        return None

    def _cloud_provider_for(self, voice: str):
        info = self.registry.resolve(voice)
        if info is None or info.engine not in self.registry.providers:
            return None, None
        return info, self.registry.providers[info.engine]

    def _cache_key_for(self, voice: str, text: str) -> str | None:
        if self.audio_cache is None:
            return None
        settings = self.cloud_store.get()
        if not settings.audio_cache_enabled:
            if self.audio_cache.entries:
                self.audio_cache.clear()
            return None
        info, provider = self._cloud_provider_for(voice)
        if info is None or provider is None or not getattr(provider, "character_billed", False):
            return None
        params = provider.cache_params(info.voice_id)
        return self.audio_cache.build_key(
            provider_id=info.engine,
            model=provider.model,
            voice_id=info.voice_id,
            text=text,
            params=params,
        )

    def _cache_lookup(self, voice: str, text: str) -> tuple[bytes | None, str | None]:
        key = self._cache_key_for(voice, text)
        if key is None or self.audio_cache is None:
            return None, None
        return self.audio_cache.get(key), key

    def _log_usage_warnings(self, provider_id: str, provider_name: str, result: dict[str, Any]) -> None:
        limit = int(result.get("limit") or 0)
        chars = int(result.get("chars") or 0)
        if result.get("new_warn_80") and limit > 0:
            self.log.warning(
                "[лимит] %s: израсходовано %d из %d символов (%s%%) — порог 80%%",
                provider_name,
                chars,
                limit,
                result.get("percent"),
            )
        if result.get("new_warn_100") and limit > 0:
            self.log.warning(
                "[лимит] %s: израсходовано %d из %d символов — лимит %d%% исчерпан",
                provider_name,
                chars,
                limit,
                100,
            )

    def _preflight_limit_fallback(self, voice: str) -> str | None:
        if self.usage_store is None:
            return None
        info, provider = self._cloud_provider_for(voice)
        if info is None or provider is None or not getattr(provider, "character_billed", False):
            return None
        limit = int(getattr(provider.settings, "monthly_char_limit", 0) or 0)
        check = self.usage_store.preflight(info.engine, limit)
        self._log_usage_warnings(info.engine, provider.display_name, check)
        if not check.get("over_limit"):
            return None
        settings = self.cloud_store.get()
        if not settings.fallback_to_local:
            return None
        preferred = settings.fallback_voice or self.store.get().default_voice
        return self._resolve_free_fallback(preferred)

    def _record_char_usage(self, voice: str, text: str) -> None:
        if self.usage_store is None:
            return
        info, provider = self._cloud_provider_for(voice)
        if info is None or provider is None or not getattr(provider, "character_billed", False):
            return
        chars = len(str(text or ""))
        if chars <= 0:
            return
        limit = int(getattr(provider.settings, "monthly_char_limit", 0) or 0)
        result = self.usage_store.add_chars(info.engine, chars, limit)
        self._log_usage_warnings(info.engine, provider.display_name, result)

    def _record_synthesis_error(self, message: str) -> None:
        """Учесть фразу, которая осталась неозвученной (запасной голос не спас)."""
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

    def _maybe_unload_idle_local_models(self) -> None:
        now = time.monotonic()
        if now < self._next_local_idle_check:
            return
        self._next_local_idle_check = now + LOCAL_MODEL_IDLE_CHECK_SEC
        try:
            unloaded = self.registry.unload_local_voices_if_idle(
                LOCAL_MODEL_IDLE_UNLOAD_SEC
            )
        except Exception as exc:  # noqa: BLE001
            self.log.warning("[озвучка] не удалось выгрузить локальные модели: %s", exc)
            return
        if unloaded:
            self.log.info(
                "[озвучка] локальные модели выгружены после простоя: %s",
                ", ".join(unloaded),
            )

    def _generation_loop(self) -> None:
        stop = self._workers_stop
        while not stop.is_set():
            try:
                job = self.gen_queue.get(timeout=0.2)
            except queue.Empty:
                self._maybe_unload_idle_local_models()
                continue
            if job is None:
                break
            if job.cancel_event.is_set():
                self._skip_job(job.id, SKIP_REASON_CANCELLED)
                continue
            self._update_job(job.id, status="synthesizing")
            gen_started = time.time()
            synth_started = time.perf_counter()
            fallback_fields: dict[str, Any] = {}
            cached_pcm, cache_key = self._cache_lookup(job.voice, job.text)
            if cached_pcm is not None:
                pcm = cached_pcm
            else:
                limit_fallback = self._preflight_limit_fallback(job.voice)
                if limit_fallback is not None:
                    try:
                        pcm = self.registry.synthesize_pcm(
                            limit_fallback, job.text, job.cancel_event
                        )
                    except Exception as exc2:  # noqa: BLE001
                        self._record_synthesis_error(str(exc2))
                        self.stats["errors"] += 1
                        self.log.error(
                            "[озвучка] ошибка резервного синтеза по лимиту (%s, %s): %s",
                            job.nick,
                            limit_fallback,
                            exc2,
                        )
                        self._update_job(job.id, status="error", error=str(exc2))
                        self._publish_status()
                        continue
                    fallback_fields = {
                        "fallback_from": job.voice,
                        "fallback_voice": limit_fallback,
                        "fallback_reason": "limit",
                    }
                else:
                    try:
                        pcm = self.registry.synthesize_pcm(job.voice, job.text, job.cancel_event)
                    except Exception as exc:  # noqa: BLE001
                        unavailable = isinstance(exc, VoiceUnavailableError)
                        fallback_voice = self._fallback_voice_for(job.voice)
                        if fallback_voice is None and unavailable:
                            # Голос удалён/недоступен у провайдера: переозвучиваем локальным
                            # голосом даже если общий резерв облака выключен.
                            settings = self.cloud_store.get()
                            preferred = settings.fallback_voice or self.store.get().default_voice
                            fallback_voice = self._resolve_free_fallback(preferred)
                        if fallback_voice is None:
                            if not unavailable:
                                self._record_synthesis_error(str(exc))
                            self.stats["errors"] += 1
                            self.log.error(
                                "[озвучка] ошибка синтеза (%s, %s): %s", job.nick, job.voice, exc
                            )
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
                            pcm = self.registry.synthesize_pcm(
                                fallback_voice, job.text, job.cancel_event
                            )
                        except Exception as exc2:  # noqa: BLE001
                            self._record_synthesis_error(str(exc2))
                            self.stats["errors"] += 1
                            self.log.error(
                                "[озвучка] ошибка резервного синтеза (%s, %s): %s",
                                job.nick,
                                fallback_voice,
                                exc2,
                            )
                            self._update_job(job.id, status="error", error=str(exc2))
                            self._publish_status()
                            continue
                        fallback_fields = {
                            "fallback_from": job.voice,
                            "fallback_voice": fallback_voice,
                            "fallback_error": str(exc)[:300],
                            "fallback_reason": "error",
                        }
                    else:
                        self._record_char_usage(job.voice, job.text)
                        if cache_key is not None and self.audio_cache is not None:
                            self.audio_cache.put(cache_key, pcm)
            synth_ms = (time.perf_counter() - synth_started) * 1000.0
            if job.cancel_event.is_set() or not pcm:
                reason = (
                    SKIP_REASON_CANCELLED if job.cancel_event.is_set() else SKIP_REASON_EMPTY_AUDIO
                )
                self._skip_job(job.id, reason)
                continue
            fx_started = time.perf_counter()
            pcm = self._process_audio(pcm)
            fx_ms = (time.perf_counter() - fx_started) * 1000.0
            actual_voice = fallback_fields.get("fallback_voice") or job.voice
            actual_info = self.registry.resolve(actual_voice)
            engine = actual_info.engine if actual_info is not None else ""
            duration_ms = max(0, int(round((len(pcm) / 2.0 / OUTPUT_RATE) * 1000.0)))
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
            self._update_job(job.id, status="ready", duration_ms=duration_ms, **fallback_fields)
            self.play_queue.put((job.id, pcm))

    def _store_overlay_audio(self, job_id: str, wav: bytes) -> None:
        self.state.store_overlay_audio(job_id, wav)

    def get_overlay_audio(self, job_id: str) -> bytes | None:
        return self.state.get_overlay_audio(job_id)

    # ------------------------------------------------------------------ audio control

    def audio_state(self) -> dict[str, Any]:
        with self._audio_lock:
            return {"volume": self._audio_volume, "muted": self._audio_muted}

    def set_audio_state(
        self, *, volume: int | None = None, muted: bool | None = None
    ) -> dict[str, Any]:
        with self._audio_lock:
            if volume is not None:
                self._audio_volume = max(0, min(100, int(volume)))
            if muted is not None:
                self._audio_muted = bool(muted)
            return {"volume": self._audio_volume, "muted": self._audio_muted}

    def playback_gain(self) -> float:
        with self._audio_lock:
            if self._audio_muted:
                return 0.0
            return self._audio_volume / 100.0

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
                    self._skip_job(job_id, SKIP_REASON_CANCELLED)
                continue
            cfg = self.store.get()
            dispatch_at = time.time()
            marks, job_entry = self.state.pop_timing_marks_and_entry(job_id)
            ready_at = float(marks.get("ready_at") or dispatch_at)
            stale_reason = _stale_skip_reason(
                job_entry or entry, cfg, dispatch_at, ready_at=ready_at
            )
            if stale_reason is not None:
                self._skip_job(job_id, stale_reason)
                continue
            engine = str(marks.get("engine") or "")
            timings: dict[str, Any] = {}
            if marks:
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
                    {
                        "id": job_id,
                        "url": f"/api/overlay/audio/{job_id}",
                        **self.audio_state(),
                    },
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
                    gain_getter=self.playback_gain,
                )
                if finished and not cancel.is_set():
                    self.stats["spoken"] += 1
                    self.log.info("[озвучка] ✓ %s: %s", job_info.get("nick", ""), job_info.get("text", ""))
                    self._update_job(job_id, status="done")
                else:
                    self._skip_job(job_id, SKIP_REASON_PLAYBACK_INTERRUPTED)
            except Exception as exc:  # noqa: BLE001
                self.stats["errors"] += 1
                self.log.error("[звук] ошибка воспроизведения: %s", exc)
                self._update_job(job_id, status="error", error=str(exc))
            finally:
                self.state.current_play_job = None
                self._publish_status()

    def skip(self, announce: bool = True, reason: str = SKIP_REASON_MANUAL) -> None:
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
        skipped = 0
        for job_id in set(active_ids) | set(drained):
            if self.state.mark_skipped(job_id, reason):
                skipped += 1
                self._finish_redemption(job_id, "CANCELED")
        if active_ids or drained:
            self.stats["skipped"] += skipped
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
        raw_text = str(text or "").strip()
        if not raw_text:
            raise ValueError("Пустой текст")
        if len(raw_text) > 300:
            raw_text = raw_text[:300]
        text = normalize_for_tts(raw_text)
        if not text:
            raise ValueError("Пустой текст после нормализации")
        synth_started = time.perf_counter()
        pcm = self.registry.synthesize_pcm(info.alias, text)
        synth_ms = (time.perf_counter() - synth_started) * 1000.0
        fx_started = time.perf_counter()
        pcm = self._process_audio(pcm, bypass=bypass_processing)
        fx_ms = (time.perf_counter() - fx_started) * 1000.0
        total_ms = synth_ms + fx_ms
        label = self._engine_label(info.engine)
        snippet = raw_text if len(raw_text) <= 60 else raw_text[:58] + "…"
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
