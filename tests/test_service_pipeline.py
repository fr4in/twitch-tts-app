from __future__ import annotations

import asyncio
import time
from pathlib import Path

from helpers import create_stub_models, requires_models

from tts_app.config import Config, ConfigStore
from tts_app.events import EventBus
from tts_app.service import TTSService
from tts_app.tts.audio_utils import pcm16_duration


def _event(text: str, message_id: str) -> dict:
    return {
        "message_id": message_id,
        "chatter_user_login": "testchan",
        "chatter_user_name": "TestChan",
        "message": {"text": text, "fragments": []},
        "badges": [{"set_id": "broadcaster", "id": "1", "info": ""}],
    }


def test_real_first_msg_flag_controls_first_message(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "config.json")
    store.save(
        Config(
            auto_start=False,
            channel="testchan",
            special_rules={"first_msg_without_command": True, "first_msg_voice": "denis"},
        )
    )
    svc = TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        models_dir=create_stub_models(tmp_path / "models"),
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
    )
    try:
        # Локально новый ник, но настоящий first-msg=0 -> без команды не принимается.
        svc.handle_chat_event(
            _event("привет без команды", "fm-not-first"), first_msg=False, received_at=time.time()
        )
        assert svc.gen_queue.qsize() == 0

        received = time.time() - 0.2
        svc.handle_chat_event(_event("привет", "fm-real-first"), first_msg=True, received_at=received)
        assert svc.gen_queue.qsize() == 1
        job = svc.gen_queue.get_nowait()
        assert job.voice == "denis"
        entry = next(j for j in svc.jobs_snapshot() if j["id"] == "fm-real-first")
        assert abs(entry["created_at"] - received) < 0.05
    finally:
        svc.users.close()


def test_chat_consumer_waits_for_irc_first_msg(tmp_path: Path) -> None:
    from tts_app.twitch.irc_first_msg import IrcChatMessage

    store = ConfigStore(tmp_path / "config.json")
    store.save(
        Config(
            auto_start=False,
            channel="testchan",
            special_rules={"first_msg_without_command": True},
        )
    )
    svc = TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        models_dir=create_stub_models(tmp_path / "models"),
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
    )

    async def scenario() -> None:
        queue: asyncio.Queue = asyncio.Queue()
        svc.first_msg_resolver.set_connected(True)
        consumer = asyncio.create_task(svc._chat_consumer_loop(queue))
        try:
            event = _event("привет", "msg-irc-1")
            await queue.put((time.time(), event))
            await asyncio.sleep(0.05)
            assert svc.gen_queue.qsize() == 0  # ждём IRC-подтверждение

            svc.first_msg_resolver.record(
                IrcChatMessage("msg-irc-1", "testchan", "привет", True)
            )
            for _ in range(30):
                if svc.gen_queue.qsize() > 0:
                    break
                await asyncio.sleep(0.01)
            assert svc.gen_queue.qsize() == 1
            job = svc.gen_queue.get_nowait()
            assert job.id == "msg-irc-1"
        finally:
            consumer.cancel()
            try:
                await consumer
            except asyncio.CancelledError:
                pass
            svc.first_msg_resolver.set_connected(False)

    try:
        asyncio.run(scenario())
    finally:
        svc.users.close()


def test_service_irc_client_error_marks_irc_unauthorized(tmp_path: Path, monkeypatch) -> None:
    from tts_app.twitch.auth import AuthError

    store = ConfigStore(tmp_path / "config.json")
    store.save(Config(auto_start=False, channel="testchan"))
    svc = TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        models_dir=create_stub_models(tmp_path / "models"),
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
    )

    class _FailingIrcClient:
        def __init__(self, *args, **kwargs):
            raise AuthError("IRC: нужен повторный вход")

    monkeypatch.setattr("tts_app.service.IrcFirstMsgClient", _FailingIrcClient)
    try:
        asyncio.run(svc._run_irc(object(), "testchan"))
        assert svc._irc_state == "unauthorized"
        assert "повторный вход" in svc._irc_message
    finally:
        svc.users.close()


@requires_models
def test_overlay_pipeline_generates_audio_and_marks_done(tmp_path: Path) -> None:
    """Полный путь: сообщение -> правила -> очередь -> синтез -> overlay -> ack."""
    store = ConfigStore(tmp_path / "config.json")
    store.save(
        Config(
            auto_start=False,
            channel="testchan",
            default_voice="natasha",
            audio={"output": "overlay", "device": None},
        )
    )
    svc = TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
    )

    async def scenario() -> None:
        await svc.startup()
        events_queue = svc.bus.subscribe()
        try:
            svc.handle_chat_event(_event("!tts привет", "msg-overlay-1"))
            deadline = time.time() + 15.0
            job_id = "msg-overlay-1"
            while time.time() < deadline:
                job = next((j for j in svc.jobs_snapshot() if j["id"] == job_id), None)
                if job and job["status"] == "playing":
                    break
                time.sleep(0.1)
            job = next((j for j in svc.jobs_snapshot() if j["id"] == job_id), None)
            assert job is not None and job["status"] == "playing", job

            # Замеры задержки: этапы синтеза/обработки/очередей и движок.
            timings = job.get("timings")
            assert isinstance(timings, dict), job
            for key in ("queue_ms", "synth_ms", "fx_ms", "play_wait_ms", "total_ms"):
                assert isinstance(timings[key], int) and timings[key] >= 0, timings
            assert timings["total_ms"] >= timings["synth_ms"]
            assert job.get("engine") == "piper"

            # Overlay подтвердил реальный старт звука.
            svc.overlay_started(job_id)
            job = next((j for j in svc.jobs_snapshot() if j["id"] == job_id), None)
            assert isinstance(job["timings"].get("first_sound_ms"), int)

            # Событие latency для тоста и строка в логе.
            await asyncio.sleep(0.05)
            latency_events = []
            while True:
                try:
                    event = events_queue.get_nowait()
                except Exception:
                    break
                if event.get("type") == "latency":
                    latency_events.append(event["data"])
            assert any(ev["job_id"] == job_id and ev["timings"]["total_ms"] == timings["total_ms"] for ev in latency_events)
            logs = [item["message"] for item in svc.ring_log.snapshot(200)]
            assert any("[задержка]" in line and "синтез" in line and "всего" in line for line in logs)

            wav = svc.get_overlay_audio(job_id)
            assert wav is not None and wav[:4] == b"RIFF"
            assert pcm16_duration(wav[44:]) > 0.2
            svc.overlay_played(job_id)
            job = next((j for j in svc.jobs_snapshot() if j["id"] == job_id), None)
            assert job is not None and job["status"] == "done"
            assert job["timings"]["first_sound_ms"] >= 0
            assert svc.stats["spoken"] == 1
        finally:
            svc.bus.unsubscribe(events_queue)
            await svc.shutdown()

    asyncio.run(scenario())
