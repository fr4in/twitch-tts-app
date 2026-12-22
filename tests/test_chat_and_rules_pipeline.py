from __future__ import annotations

import asyncio
import time
from pathlib import Path

from helpers import create_stub_models

from tts_app.config import Config, ConfigStore
from tts_app.events import EventBus
from tts_app.service import TTSService
from tts_app.twitch.chat import parse_chat_event


def make_event(nick: str = "viewer", text: str = "!tts привет", badges: list | None = None, message_id: str = "m1") -> dict:
    return {
        "message_id": message_id,
        "chatter_user_login": nick,
        "chatter_user_name": nick.capitalize(),
        "message": {"text": text, "fragments": []},
        "badges": badges or [],
    }


def test_parse_chat_event_roles() -> None:
    msg = parse_chat_event(
        make_event(
            nick="testchan",
            badges=[
                {"set_id": "moderator", "id": "1", "info": ""},
                {"set_id": "subscriber", "id": "12", "info": ""},
            ],
        ),
        "testchan",
    )
    assert msg is not None
    assert msg.is_broadcaster is True
    assert msg.is_mod is True
    assert msg.is_subscriber is True
    assert msg.is_vip is False
    assert msg.text == "!tts привет"


def make_service(tmp_path: Path, **cfg_kwargs) -> TTSService:
    store = ConfigStore(tmp_path / "config.json")
    store.save(Config(auto_start=False, channel="testchan", **cfg_kwargs))
    return TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        models_dir=create_stub_models(tmp_path / "models"),
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
    )


def test_handle_chat_event_enqueues_and_dedupes(tmp_path: Path) -> None:
    svc = make_service(tmp_path, allow_roles={"all": True})
    try:
        # первое сообщение от зрителя: записывается как first_seen, команда проходит
        svc.handle_chat_event(make_event(nick="viewer", text="!tts привет", message_id="m1"))
        assert svc.gen_queue.qsize() == 1
        job = svc.gen_queue.get_nowait()
        assert job.voice == "f1"
        assert job.text == "привет"
        assert len(svc.jobs_snapshot()) == 1

        # дубликат message_id игнорируется
        svc.handle_chat_event(make_event(nick="viewer", text="!tts привет", message_id="m1"))
        assert svc.gen_queue.qsize() == 0

        # кулдаун для роли all = 15с — второе сообщение отсекается
        svc.handle_chat_event(make_event(nick="viewer", text="!tts снова", message_id="m2"))
        assert svc.gen_queue.qsize() == 0
        assert len(svc.jobs_snapshot()) == 1

        # другой пользователь (broadcaster) проходит без кулдауна
        svc.handle_chat_event(make_event(nick="testchan", text="!tts команда", message_id="m3"))
        assert svc.gen_queue.qsize() == 1
        job2 = svc.gen_queue.get_nowait()
        assert job2.level == "broadcaster"
        assert len(svc.jobs_snapshot()) == 2
    finally:
        svc.users.close()


def test_handle_chat_event_whitelist_voice_and_first_msg(tmp_path: Path) -> None:
    svc = make_service(tmp_path)
    try:
        svc.users.set_user("viewer", level="whitelist", voice="irina", speak_nick=True, no_command=True)
        svc.handle_chat_event(make_event(nick="viewer", text="привет без команды", message_id="m10"))
        assert svc.gen_queue.qsize() == 1
        job = svc.gen_queue.get_nowait()
        assert job.voice == "irina"
        assert job.text == "viewer пишет: привет без команды"
        # пользователь уже виден -> второй раз не first-msg
        assert svc.users.get_user("viewer") is not None
    finally:
        svc.users.close()


def test_service_combines_eventsub_and_irc_states_and_counts_connection_errors(tmp_path: Path) -> None:
    svc = make_service(tmp_path)
    try:
        svc._bot_running = lambda: True  # type: ignore[method-assign]
        svc._eventsub_state = "connecting"
        svc._irc_state = "connecting"

        svc._on_twitch_state("connected", "Чат #testchan подключён")
        assert svc.bot_state == "reconnecting"  # EventSub готов, IRC ещё подключается

        svc._on_irc_state("connected", "IRC подключён к #testchan")
        assert svc.bot_state == "connected"

        errors = svc.stats["errors"]
        svc._on_irc_state("reconnecting", "IRC: соединение потеряно, переподключаюсь…")
        assert svc.bot_state == "reconnecting"
        assert svc.stats["errors"] == errors + 1

        # Повторные попытки в том же эпизоде обрыва не увеличивают счётчик.
        svc._on_irc_state("reconnecting", "IRC: соединение потеряно, переподключаюсь…")
        assert svc.stats["errors"] == errors + 1

        svc._on_irc_state("connected", "IRC подключён к #testchan")
        assert svc.bot_state == "connected"

        svc._on_twitch_state("reconnecting", "Соединение с Twitch потеряно")
        assert svc.bot_state == "reconnecting"
        assert svc.stats["errors"] == errors + 2

        svc._on_twitch_state("connected", "Чат #testchan подключён")
        assert svc.bot_state == "connected"
    finally:
        svc.users.close()


def test_overlay_started_sets_playback_fields_and_clears_after_played(tmp_path: Path) -> None:
    svc = make_service(tmp_path, allow_roles={"all": True})
    try:
        svc.handle_chat_event(make_event(nick="testchan", text="!tts привет", message_id="m30"))
        job = svc.jobs_snapshot()[0]
        svc._update_job(job["id"], status="playing", duration_ms=4200, play_started_at=None)
        waiting = svc.get_status()["current_job"]
        assert waiting is not None
        assert waiting["duration_ms"] == 4200
        assert waiting["play_started_at"] is None

        svc.overlay_started(job["id"])
        speaking = svc.get_status()["current_job"]
        assert speaking is not None
        assert isinstance(speaking["play_started_at"], float)
        assert speaking["duration_ms"] == 4200

        svc.overlay_played(job["id"])
        assert svc.get_status()["current_job"] is None
    finally:
        svc.users.close()


def test_service_applies_supertonic_speed_to_engine(tmp_path: Path) -> None:
    svc = make_service(tmp_path, supertonic_speed=0.85, supertonic_speeds={"f1": 0.8})
    try:
        engine = svc.registry.supertonic
        assert engine.speed == 0.85
        assert engine.voice_speeds == {"F1": 0.8}
        asyncio.run(svc.apply_config({"supertonic_speed": 1.1, "supertonic_speeds": {"m1": 1.0}}))
        assert engine.speed == 1.1
        # deep_merge сохраняет ранее настроенную скорость F1 и добавляет M1.
        assert engine.voice_speeds == {"F1": 0.8, "M1": 1.0}
        assert svc.store.get().supertonic_speed == 1.1
    finally:
        svc.users.close()


def test_skip_marks_active_jobs_skipped(tmp_path: Path) -> None:
    svc = make_service(tmp_path, allow_roles={"all": True})
    try:
        svc.handle_chat_event(make_event(nick="testchan", text="!tts раз", message_id="m20"))
        assert svc.gen_queue.qsize() == 1
        svc.skip(announce=False)
        assert svc.gen_queue.qsize() == 0
        jobs = svc.jobs_snapshot()
        assert jobs and jobs[0]["status"] == "skipped"
        assert svc.stats["skipped"] >= 1
    finally:
        svc.users.close()
