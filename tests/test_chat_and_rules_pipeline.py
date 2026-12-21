from __future__ import annotations

import time
from pathlib import Path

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
