"""Очереди, задания и overlay-аудио TTS-пайплайна."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any

ACTIVE_STATUSES = ("queued", "synthesizing", "ready", "playing")
TERMINAL_STATUSES = ("done", "skipped", "error")
MAX_HISTORY_JOBS = 120
MAX_OVERLAY_AUDIO = 40
OVERLAY_AUDIO_TTL = 900.0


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
