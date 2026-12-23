from __future__ import annotations

import asyncio
import time
from pathlib import Path

from helpers import create_stub_models

from tts_app.config import Config, ConfigStore
from tts_app.events import EventBus
from tts_app.service import TTSService
from tts_app.tts.providers import ProviderError


def _event(text: str, message_id: str, nick: str = "viewer", *, broadcaster: bool = False) -> dict:
    badges = [{"set_id": "broadcaster", "id": "1", "info": ""}] if broadcaster else []
    return {
        "message_id": message_id,
        "chatter_user_login": nick,
        "chatter_user_name": nick,
        "message": {"text": text, "fragments": []},
        "badges": badges,
    }


def _service(tmp_path: Path, config: dict) -> TTSService:
    data = {
        "auto_start": False,
        "channel": "testchan",
        "default_voice": "f1",
        "allow_roles": {"all": True},
        "cooldown": {"all": 0, "subscriber": 0, "vip": 0, "mod": 0, "broadcaster": 0, "whitelist": 0},
        "max_chars": {"all": 80, "subscriber": 150, "vip": 150, "mod": 300, "broadcaster": 500, "whitelist": 200},
    }
    data.update(config)
    store = ConfigStore(tmp_path / "config.json")
    store.save(Config.model_validate(data))
    return TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        models_dir=create_stub_models(tmp_path / "models"),
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
    )


def test_service_all_messages_with_commandless_messages(tmp_path: Path) -> None:
    svc = _service(tmp_path, {"all_messages": {"enabled": True}, "fast_chat": {"enabled": False}})
    try:
        aliases = sorted(svc.registry.available_aliases())
        assert aliases
        explicit_voice = aliases[-1]

        svc.handle_chat_event(_event("привет чат", "am-1", "viewer1"))
        assert svc.gen_queue.qsize() == 1
        job = svc.gen_queue.get_nowait()
        assert job.text == "привет чат"
        assert job.voice == "f1"

        svc.handle_chat_event(
            _event(f"!tts {explicit_voice} привет мир", "am-2", "viewer2")
        )
        assert svc.gen_queue.qsize() == 1
        job = svc.gen_queue.get_nowait()
        assert job.text == "привет мир"
        assert job.voice == explicit_voice
    finally:
        svc.users.close()


def test_service_all_messages_respects_roles(tmp_path: Path) -> None:
    svc = _service(
        tmp_path,
        {
            "all_messages": {"enabled": True},
            "fast_chat": {"enabled": False},
            "allow_roles": {"all": False},
        },
    )
    try:
        svc.handle_chat_event(_event("привет", "am-denied", "viewer1"))
        assert svc.gen_queue.qsize() == 0

        svc.handle_chat_event(_event("привет", "am-broadcaster", "testchan", broadcaster=True))
        assert svc.gen_queue.qsize() == 1
    finally:
        svc.users.close()


def test_fast_chat_throttles_pause_and_queue_then_recovers(tmp_path: Path) -> None:
    svc = _service(
        tmp_path,
        {
            "all_messages": {"enabled": True},
            "fast_chat": {
                "enabled": True,
                "threshold": 5,
                "window_sec": 10,
                "pause_sec": 3,
                "max_queue": 5,
                "max_backlog_sec": 0,
            },
            "max_queue": 30,
        },
    )
    try:
        # 5 сообщений за 2 с — порог «больше 5» ещё не exceeded, всё озвучивается.
        times = [100.0, 100.5, 101.0, 101.5, 102.0]
        for index, stamp in enumerate(times):
            svc.handle_chat_event(
                _event(f"привет {index}", f"fast-{index}", f"user{index}"), received_at=stamp
            )
        assert svc.gen_queue.qsize() == 5
        assert svc.stats["skipped"] == 0

        # 6-е за 10 с включает быстрый режим; пауза 3 с ещё не прошла — пропуск.
        svc.handle_chat_event(_event("привет 6", "fast-6", "user6"), received_at=102.5)
        assert svc.gen_queue.qsize() == 5
        assert svc.stats["skipped"] == 1
        logs = [item["message"] for item in svc.ring_log.snapshot(200)]
        assert any("чат слишком быстрый" in line for line in logs)

        # В быстром режиме пауза выдержана, но очередь уже 5 (fast_chat.max_queue).
        svc.handle_chat_event(_event("привет 7", "fast-7", "user7"), received_at=105.5)
        assert svc.gen_queue.qsize() == 5
        assert svc.stats["skipped"] == 2

        # Когда окно очистилось от старой пачки, снова обычный режим.
        svc.handle_chat_event(_event("привет 8", "fast-8", "user8"), received_at=113.5)
        assert svc.gen_queue.qsize() == 6
        assert svc.stats["skipped"] == 2
    finally:
        svc.users.close()


def test_fast_chat_disabled_does_not_throttle(tmp_path: Path) -> None:
    svc = _service(
        tmp_path,
        {
            "all_messages": {"enabled": True},
            "fast_chat": {"enabled": False, "threshold": 2, "pause_sec": 5, "max_queue": 1},
            "max_queue": 30,
        },
    )
    try:
        for index in range(8):
            svc.handle_chat_event(
                _event(f"привет {index}", f"nofast-{index}", f"user{index}"),
                received_at=100.0 + index * 0.1,
            )
        assert svc.gen_queue.qsize() == 8
        assert svc.stats["skipped"] == 0
    finally:
        svc.users.close()


def test_repeated_synthesis_errors_stop_bot_with_reason(tmp_path: Path, monkeypatch) -> None:
    svc = _service(tmp_path, {"all_messages": {"enabled": True}, "fast_chat": {"enabled": False}})

    def boom(*_args, **_kwargs):
        raise ProviderError("Fish Audio ответил 429: too many requests")

    monkeypatch.setattr(svc.registry, "synthesize_pcm", boom)

    async def scenario() -> None:
        await svc.startup()
        try:
            for index in range(3):
                svc.handle_chat_event(
                    _event("привет", f"err-{index}", f"user{index}"), received_at=100.0 + index
                )
            deadline = time.time() + 5.0
            while time.time() < deadline and svc.bot_state != "error":
                await asyncio.sleep(0.05)
            assert svc.bot_state == "error", (svc.bot_state, svc.bot_message)
            assert "ошибки синтеза" in svc.bot_message
            assert "429" in svc.bot_message
            logs = [item["message"] for item in svc.ring_log.snapshot(200)]
            assert any("остановлен" in line and "ошибки синтеза" in line for line in logs)
        finally:
            await svc.shutdown()

    asyncio.run(scenario())
