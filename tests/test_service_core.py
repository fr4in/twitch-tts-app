from __future__ import annotations

import asyncio

import pytest


def test_start_bot_requires_channel_and_authorization(service) -> None:
    svc = service
    svc.store.update({"channel": "", "auto_start": False})
    with pytest.raises(ValueError, match="канал"):
        asyncio.run(svc.start_bot())
    assert svc.bot_state == "stopped"

    svc.store.update({"channel": "testchan"})
    with pytest.raises(ValueError, match="войдите"):
        asyncio.run(svc.start_bot())
    assert svc.bot_state == "unauthorized"
    asyncio.run(svc.stop_bot())
    assert svc.bot_state == "stopped"


def test_provider_snapshot_and_fallback_validation(service) -> None:
    svc = service
    snapshot = svc.providers_snapshot()
    assert [item["id"] for item in snapshot["providers"]] == [
        "fish",
        "elevenlabs",
        "openai",
        "google",
        "azure",
        "edge",
        "yandex",
        "local_tts",
    ]
    assert snapshot["fallback"] == {"to_local": True, "voice": ""}
    assert any(voice["alias"] == "f1" for voice in snapshot["local_voices"])

    with pytest.raises(ValueError, match="Локальный голос недоступен"):
        svc.update_fallback({"voice": "missing_voice"})

    fallback = svc.update_fallback({"voice": "piper_natasha"})
    assert fallback == {"to_local": True, "voice": "natasha"}
    assert svc.cloud_store.get().fallback_voice == "natasha"


def test_shutdown_stops_bot_workers_then_closes_users(service, monkeypatch) -> None:
    svc = service
    calls: list[str] = []

    async def fake_stop_keepalive() -> None:
        calls.append("keepalive")

    async def fake_cancel_oauth() -> None:
        calls.append("oauth")

    async def fake_stop_bot() -> None:
        calls.append("stop_bot")

    monkeypatch.setattr(svc, "_stop_token_keepalive", fake_stop_keepalive)
    monkeypatch.setattr(svc, "_cancel_oauth", fake_cancel_oauth)
    monkeypatch.setattr(svc, "stop_bot", fake_stop_bot)
    monkeypatch.setattr(svc, "_stop_workers", lambda: calls.append("workers"))
    monkeypatch.setattr(svc.registry, "close", lambda: calls.append("providers"))
    monkeypatch.setattr(svc.usage_store, "close", lambda: calls.append("usage"))
    monkeypatch.setattr(svc.users, "close", lambda: calls.append("users"))

    asyncio.run(svc.shutdown())

    assert calls == [
        "keepalive",
        "oauth",
        "stop_bot",
        "workers",
        "providers",
        "usage",
        "users",
    ]
