from __future__ import annotations

import threading
import time

from tts_app.config import Config
from tts_app.pipeline import PipelineState, _stale_skip_reason
from tts_app.tts.registry import VoiceRegistry


def _event(
    text: str,
    message_id: str,
    nick: str = "viewer",
    *,
    subscriber: bool = False,
    vip: bool = False,
    mod: bool = False,
    broadcaster: bool = False,
) -> dict:
    badges = []
    if broadcaster:
        badges.append({"set_id": "broadcaster", "id": "1", "info": ""})
    if mod:
        badges.append({"set_id": "moderator", "id": "1", "info": ""})
    if vip:
        badges.append({"set_id": "vip", "id": "1", "info": ""})
    if subscriber:
        badges.append({"set_id": "subscriber", "id": "1", "info": ""})
    return {
        "message_id": message_id,
        "chatter_user_login": nick,
        "chatter_user_name": nick,
        "message": {"text": text, "fragments": []},
        "badges": badges,
    }


def test_all_messages_allows_subscriber_when_all_roles_enabled(service) -> None:
    svc = service
    svc.store.update(
        {
            "all_messages": {"enabled": True},
            "allow_roles": {"all": True, "subscriber": False, "vip": False, "mod": False},
            "fast_chat": {"enabled": False},
        }
    )

    svc.handle_chat_event(
        _event("жених приехал", "mixnik-1", "mixnik13", subscriber=True)
    )

    assert svc.gen_queue.qsize() == 1
    job = svc.gen_queue.get_nowait()
    assert job.nick == "mixnik13"
    assert job.text == "жених приехал"


def test_all_messages_records_permission_skip_reason(service) -> None:
    svc = service
    svc.store.update(
        {
            "all_messages": {"enabled": True},
            "allow_roles": {"all": False, "subscriber": False, "vip": False, "mod": False},
            "fast_chat": {"enabled": False},
        }
    )

    svc.handle_chat_event(
        _event("привет", "deny-1", "subfan", subscriber=True)
    )

    assert svc.gen_queue.qsize() == 0
    skipped = [job for job in svc.jobs_snapshot() if job["status"] == "skipped"]
    assert len(skipped) == 1
    assert skipped[0]["skip_reason"] == "Нет доступа: подписчик"
    assert svc.stats["skipped"] == 1
    logs = [item["message"] for item in svc.ring_log.snapshot(100)]
    assert any("нет доступа" in line for line in logs)


def test_all_messages_records_cooldown_skip_reason(service) -> None:
    svc = service
    svc.store.update(
        {
            "all_messages": {"enabled": True},
            "allow_roles": {"all": True},
            "cooldown": {"all": 10},
            "fast_chat": {"enabled": False},
        }
    )

    svc.handle_chat_event(_event("раз", "cd-1", "viewer"))
    assert svc.gen_queue.qsize() == 1
    svc.handle_chat_event(_event("два", "cd-2", "viewer"))

    assert svc.gen_queue.qsize() == 1
    skipped = [job for job in svc.jobs_snapshot() if job["status"] == "skipped"]
    assert len(skipped) == 1
    assert skipped[0]["skip_reason"].startswith("Кулдаун: осталось")
    assert svc.stats["skipped"] == 1


def test_fast_chat_skips_are_visible_with_reason(service) -> None:
    svc = service
    svc.store.update(
        {
            "all_messages": {"enabled": True},
            "allow_roles": {"all": True},
            "cooldown": {"all": 0},
            "fast_chat": {
                "enabled": True,
                "threshold": 5,
                "window_sec": 10,
                "pause_sec": 3,
                "max_queue": 5,
                "max_backlog_sec": 0,
            },
            "max_queue": 30,
        }
    )

    for index, stamp in enumerate([100.0, 100.5, 101.0, 101.5, 102.0]):
        svc.handle_chat_event(
            _event(f"привет {index}", f"fast-{index}", f"user{index}"),
            received_at=stamp,
        )
    assert svc.stats["skipped"] == 0

    svc.handle_chat_event(_event("привет 6", "fast-6", "user6"), received_at=102.5)
    assert svc.stats["skipped"] == 1
    first_skips = [j for j in svc.jobs_snapshot() if j["status"] == "skipped"]
    assert [j["skip_reason"] for j in first_skips] == ["Быстрый чат: пауза 3 с"]

    svc.handle_chat_event(_event("привет 7", "fast-7", "user7"), received_at=105.5)
    assert svc.stats["skipped"] == 2
    second_skips = [j for j in svc.jobs_snapshot() if j["status"] == "skipped"]
    assert [j["skip_reason"] for j in second_skips] == [
        "Быстрый чат: пауза 3 с",
        "Быстрый чат: очередь заполнена (5)",
    ]

    svc.handle_chat_event(_event("привет 8", "fast-8", "user8"), received_at=113.5)
    assert svc.gen_queue.qsize() == 6


def test_normal_queue_overflow_records_reason(service) -> None:
    svc = service
    svc.store.update(
        {
            "allow_roles": {"all": True},
            "cooldown": {"all": 0},
            "fast_chat": {"enabled": False},
            "max_queue": 1,
        }
    )

    svc.handle_chat_event(_event("!tts раз", "ov-1", "viewer1"))
    svc.handle_chat_event(_event("!tts два", "ov-2", "viewer2"))

    assert svc.gen_queue.qsize() == 1
    skipped = [job for job in svc.jobs_snapshot() if job["status"] == "skipped"]
    assert len(skipped) == 1
    assert skipped[0]["skip_reason"] == "Очередь переполнена (1)"
    assert svc.stats["skipped"] == 1


def test_backlog_guard_skips_and_records_reason(service) -> None:
    svc = service
    svc.store.update(
        {
            "allow_roles": {"all": True},
            "cooldown": {"all": 0},
            "fast_chat": {
                "enabled": True,
                "threshold": 100,
                "window_sec": 10,
                "pause_sec": 0,
                "max_queue": 30,
                "max_backlog_sec": 3.0,
            },
        }
    )
    now = time.time()
    svc._pipeline.state.add_job(
        "playing-1",
        {
            "id": "playing-1",
            "nick": "other",
            "display_name": "Other",
            "voice": "f1",
            "text": "длинная фраза",
            "speak_text": "длинная фраза",
            "level": "all",
            "status": "playing",
            "duration_ms": 7000,
            "play_started_at": now - 1.0,
            "created_at": now - 1.0,
            "updated_at": now - 1.0,
        },
        threading.Event(),
    )

    svc.handle_chat_event(_event("!tts привет", "backlog-1", "viewer1"))

    assert svc.gen_queue.qsize() == 0
    skipped = [job for job in svc.jobs_snapshot() if job["id"] == "backlog-1"]
    assert len(skipped) == 1
    assert skipped[0]["status"] == "skipped"
    assert skipped[0]["skip_reason"].startswith("Быстрый чат: отставание")


def test_estimated_backlog_sums_playing_ready_and_queued() -> None:
    state = PipelineState()
    now = 1000.0
    state.add_job(
        "ready",
        {"id": "ready", "status": "ready", "duration_ms": 2000, "created_at": now},
        threading.Event(),
    )
    state.add_job(
        "queued",
        {"id": "queued", "status": "queued", "text": "x" * 20, "created_at": now},
        threading.Event(),
    )
    assert state.estimated_backlog_ms(now) == 2000 + 1800 + 800
    state.add_job(
        "playing",
        {
            "id": "playing",
            "status": "playing",
            "duration_ms": 5000,
            "play_started_at": now - 1.0,
            "created_at": now - 1.0,
        },
        threading.Event(),
    )
    assert state.estimated_backlog_ms(now) == 2000 + 1800 + 800 + 4000


def test_backlog_guard_counts_queued_synthesis_without_playing(service) -> None:
    svc = service
    svc.store.update(
        {
            "allow_roles": {"all": True},
            "cooldown": {"all": 0},
            "fast_chat": {
                "enabled": True,
                "threshold": 100,
                "window_sec": 10,
                "pause_sec": 0,
                "max_queue": 30,
                "max_backlog_sec": 3.0,
            },
        }
    )

    svc.handle_chat_event(_event("!tts " + "а" * 40, "burst-1", "viewer1"))
    assert svc.gen_queue.qsize() == 1

    svc.handle_chat_event(_event("!tts второе", "burst-2", "viewer2"))

    assert svc.gen_queue.qsize() == 1
    second = next(
        job for job in svc.jobs_snapshot() if job["id"] == "burst-2"
    )
    assert second["status"] == "skipped"
    assert second["skip_reason"].startswith("Быстрый чат: отставание")


def test_stale_skip_reason_uses_playback_wait_not_synthesis_age() -> None:
    entry = {"created_at": 100.0}
    cfg = Config.model_validate({"fast_chat": {"enabled": True, "max_backlog_sec": 3.0}})
    # Медленный синтез (например, Fish 10 секунд) сам по себе не должен приводить к пропуску.
    assert _stale_skip_reason(entry, cfg, 125.0, ready_at=124.9) is None
    assert _stale_skip_reason(entry, cfg, 104.0, ready_at=100.0) is None
    assert (
        _stale_skip_reason(entry, cfg, 105.1, ready_at=100.0)
        == "Устарело: ожидание 5.1 с"
    )

    cfg_off = Config.model_validate({"fast_chat": {"enabled": False, "max_backlog_sec": 3.0}})
    assert _stale_skip_reason(entry, cfg_off, 200.0, ready_at=100.0) is None

    cfg_zero = Config.model_validate({"fast_chat": {"enabled": True, "max_backlog_sec": 0}})
    assert _stale_skip_reason(entry, cfg_zero, 200.0, ready_at=100.0) is None


def test_manual_and_custom_skip_reasons_are_saved(service) -> None:
    svc = service
    svc.store.update(
        {
            "allow_roles": {"all": True},
            "cooldown": {"all": 0},
            "fast_chat": {"enabled": False},
        }
    )

    svc.handle_chat_event(_event("!tts раз", "skip-1", "viewer1"))
    svc.skip(announce=False)
    svc.handle_chat_event(_event("!tts два", "skip-2", "viewer2"))
    svc.skip(announce=False, reason="Бот остановлен")

    skipped = [job for job in svc.jobs_snapshot() if job["status"] == "skipped"]
    assert [(job["id"], job["skip_reason"]) for job in skipped] == [
        ("skip-1", "Пропуск вручную"),
        ("skip-2", "Бот остановлен"),
    ]


def _latency_payload(*, synth_ms: int, total_ms: int) -> dict:
    return {
        "queue_ms": 50,
        "synth_ms": synth_ms,
        "fx_ms": 1,
        "play_wait_ms": max(0, total_ms - synth_ms - 51),
        "total_ms": total_ms,
    }


def test_queue_status_exposes_backlog_and_fast_chat(service) -> None:
    svc = service
    svc.store.update(
        {
            "allow_roles": {"all": True},
            "cooldown": {"all": 0},
            "fast_chat": {
                "enabled": True,
                "threshold": 2,
                "window_sec": 10,
                "pause_sec": 0,
                "max_queue": 30,
                "max_backlog_sec": 0,
            },
            "max_queue": 30,
        }
    )
    now = time.time()
    for index in range(3):
        svc.handle_chat_event(
            _event(f"!tts msg{index}", f"q-{index}", f"user{index}"),
            received_at=now,
        )

    queue = svc.get_status()["queue"]
    assert queue["active"] == 3
    assert queue["generation"] == 3
    assert queue["backlog_ms"] > 0
    assert queue["fast_chat_active"] is True


def test_latency_warning_only_for_slow_synthesis(service) -> None:
    svc = service
    pipeline = svc._pipeline
    events: list[tuple[str, dict]] = []
    pipeline._publish = lambda event_type, data: events.append((event_type, data))
    entry = {"id": "lat-1", "nick": "viewer", "voice": "f1"}

    before = len(svc.ring_log.snapshot(500))
    pipeline._announce_latency(entry, "piper", _latency_payload(synth_ms=100, total_ms=5000))
    messages = [item["message"] for item in svc.ring_log.snapshot(500)][before:]
    assert any("[задержка]" in line for line in messages)
    assert not any("медленный синтез" in line for line in messages)
    assert events[-1][0] == "latency"
    assert events[-1][1]["slow_synth"] is False

    before = len(svc.ring_log.snapshot(500))
    pipeline._announce_latency(
        entry, "fish/s3-pro-free", _latency_payload(synth_ms=4200, total_ms=4215)
    )
    messages = [item["message"] for item in svc.ring_log.snapshot(500)][before:]
    assert any("медленный синтез" in line for line in messages)
    assert events[-1][0] == "latency"
    assert events[-1][1]["slow_synth"] is True


def test_registry_warmup_local_voices(tmp_path, monkeypatch) -> None:
    registry = VoiceRegistry(tmp_path / "models", data_dir=tmp_path / "data")
    calls: list[str] = []
    monkeypatch.setattr(registry.supertonic, "warmup", lambda: calls.append("supertonic"))
    monkeypatch.setattr(
        registry.piper, "available_voices", lambda: ["natasha", "irina"]
    )
    monkeypatch.setattr(
        registry.piper, "warmup", lambda alias: calls.append(alias)
    )

    warmed = registry.warmup_local_voices("f1", "natasha")

    assert calls == ["supertonic", "natasha"]
    assert warmed == ["supertonic", "natasha"]
