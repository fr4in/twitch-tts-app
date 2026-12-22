from __future__ import annotations

import asyncio
import logging
import threading
import time

from tts_app.pipeline import MAX_OVERLAY_AUDIO, OVERLAY_AUDIO_TTL, PipelineState
from tts_app.providers_facade import ProviderFacade


def test_worker_stop_joins_and_restart_uses_fresh_stop_event(service) -> None:
    pipeline = service._pipeline
    service._start_workers()
    first_event = pipeline._workers_stop
    first_threads = list(pipeline._worker_threads)
    try:
        assert [thread.name for thread in first_threads] == ["tts-generation", "tts-playback"]
        assert all(thread.is_alive() for thread in first_threads)

        service._stop_workers()

        assert all(not thread.is_alive() for thread in first_threads)
        assert first_event.is_set()

        service._start_workers()
        assert pipeline._workers_stop is not first_event
        assert not pipeline._workers_stop.is_set()
        assert all(thread.is_alive() for thread in pipeline._worker_threads)
    finally:
        service._stop_workers()


def test_overlay_audio_ttl_on_read_and_refresh_moves_to_end() -> None:
    state = PipelineState()
    state.store_overlay_audio("expired", b"old", now=100.0)
    assert state.get_overlay_audio("expired", now=100.0 + OVERLAY_AUDIO_TTL) == b"old"
    assert state.get_overlay_audio("expired", now=100.0 + OVERLAY_AUDIO_TTL + 0.1) is None
    assert "expired" not in state._overlay_audio

    for index in range(MAX_OVERLAY_AUDIO):
        state.store_overlay_audio(f"j{index}", bytes([index]), now=200.0)
    state.store_overlay_audio("j0", b"refreshed", now=201.0)
    state.store_overlay_audio("new", b"new", now=201.0)

    assert state.get_overlay_audio("j0", now=201.0) == b"refreshed"
    assert state.get_overlay_audio("new", now=201.0) == b"new"
    assert state.get_overlay_audio("j1", now=201.0) is None


def test_request_emergency_stop_logs_background_failure(service, monkeypatch) -> None:
    runner = service._twitch

    async def boom(reason: str) -> None:
        raise RuntimeError(f"boom: {reason}")

    monkeypatch.setattr(runner, "emergency_stop", boom)

    async def scenario() -> None:
        service._loop = asyncio.get_running_loop()
        runner.request_emergency_stop("test")
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    logs = [item["message"] for item in service.ring_log.snapshot(100)]
    assert any("ошибка аварийной остановки" in line and "boom" in line for line in logs)


def test_stop_twitch_task_clears_client_reference(service) -> None:
    service._twitch_client = object()
    asyncio.run(service._stop_twitch_task())
    assert service._twitch_client is None


def test_synthesis_error_callback_runs_outside_lock(service) -> None:
    pipeline = service._pipeline
    calls: list[tuple[str, bool]] = []

    def callback(reason: str) -> None:
        calls.append((reason, pipeline._synthesis_lock.locked()))

    pipeline._on_emergency_stop = callback
    for _ in range(3):
        pipeline._record_synthesis_error("boom")

    assert len(calls) == 1
    assert calls[0][1] is False
    assert "boom" in calls[0][0]


def test_skip_publishes_jobs_snapshot_once(service, monkeypatch) -> None:
    events: list[str] = []
    monkeypatch.setattr(service, "_publish", lambda event_type, _data: events.append(event_type))
    for job_id in ("skip-1", "skip-2"):
        service._pipeline.state.add_job(
            job_id,
            {
                "id": job_id,
                "status": "queued",
                "created_at": time.time(),
                "updated_at": time.time(),
            },
            threading.Event(),
        )

    service.skip(announce=False)

    assert events.count("jobs") == 1
    assert [job["status"] for job in service.jobs_snapshot()] == ["skipped", "skipped"]


class _FakeProvider:
    display_name = "Fish Audio"

    def __init__(self) -> None:
        self.updated: list[tuple[str, dict]] = []

    def check_health(self, *, force: bool = False) -> dict:
        assert force is True
        return {"ok": True, "message": "ok"}

    def update_voice(self, alias: str, patch: dict) -> dict:
        self.updated.append((alias, patch))
        return {"name": "Вася"}


class _FakeRegistry:
    def __init__(self) -> None:
        self.provider = _FakeProvider()
        self.refreshed = 0

    def get_provider(self, provider_id: str) -> _FakeProvider:
        assert provider_id == "fish"
        return self.provider

    def refresh_catalog(self) -> None:
        self.refreshed += 1

    def provider_describe(self, provider_id: str) -> dict:
        return {"id": provider_id}


def test_provider_check_and_fish_update_publish_status() -> None:
    registry = _FakeRegistry()
    published: list[bool] = []
    facade = ProviderFacade(
        registry=registry,
        cloud_store=object(),
        log=logging.getLogger("test.providers"),
        publish_status=lambda: published.append(True),
    )

    assert facade.check_provider("fish") == {"id": "fish"}
    assert facade.update_fish_voice("fish_vasya", {"speed": 1.1}) == {"id": "fish"}

    assert published == [True, True]
    assert registry.refreshed == 1
    assert registry.provider.updated == [("fish_vasya", {"speed": 1.1})]
