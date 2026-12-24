from __future__ import annotations

import asyncio
import base64
import io
import time
import wave
from pathlib import Path

import httpx
import numpy as np
from helpers import create_stub_models

from tts_app.config import Config, ConfigStore
from tts_app.events import EventBus
from tts_app.service import TTSService
from tts_app.tts.audio_utils import OUTPUT_RATE
from tts_app.tts.providers import CloudTtsStore


def make_pcm(seconds: float = 0.1) -> bytes:
    t = np.linspace(0, seconds, int(OUTPUT_RATE * seconds), endpoint=False)
    samples = (np.sin(2 * np.pi * 440 * t) * 0.2 * 32767).astype("<i2")
    return samples.tobytes()


def make_wav(pcm: bytes) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(OUTPUT_RATE)
        handle.writeframes(pcm)
    return buffer.getvalue()


def _chat_event(text: str, message_id: str) -> dict:
    return {
        "message_id": message_id,
        "chatter_user_login": "testchan",
        "chatter_user_name": "TestChan",
        "message": {"text": text, "fragments": []},
        "badges": [{"set_id": "broadcaster", "id": "1", "info": ""}],
    }


def _make_service(
    tmp_path: Path,
    *,
    google_limit: int = 0,
    fallback_to_local: bool = True,
    fallback_voice: str = "edge_svetlana",
    cache_enabled: bool = False,
):
    google_calls: list[httpx.Request] = []
    edge_calls: list[tuple[str, str]] = []
    pcm = make_pcm()
    wav = make_wav(pcm)

    def handler(request: httpx.Request) -> httpx.Response:
        google_calls.append(request)
        return httpx.Response(
            200, json={"audioContent": base64.b64encode(wav).decode("ascii")}
        )

    store = ConfigStore(tmp_path / "config.json")
    store.save(
        Config(
            auto_start=False,
            channel="testchan",
            default_voice="natasha",
            audio={"output": "overlay", "device": None},
            fast_chat={"enabled": False},
            cooldown={
                "all": 0,
                "subscriber": 0,
                "vip": 0,
                "mod": 0,
                "broadcaster": 0,
                "whitelist": 0,
            },
        )
    )
    cloud_store = CloudTtsStore(tmp_path / "cloud_tts.json")
    cloud_store.update_provider(
        "google",
        {
            "enabled": True,
            "api_key": "sk-test-secret-123",
            "model": "demo",
            "voice": "voice",
            "monthly_char_limit": google_limit,
        },
    )
    cloud_store.update_provider("edge", {"enabled": True})
    cloud_store.update_fallback(
        {"fallback_to_local": fallback_to_local, "fallback_voice": fallback_voice}
    )
    cloud_store.update_cache({"enabled": cache_enabled})
    svc = TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        models_dir=create_stub_models(tmp_path / "models"),
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
        data_dir=tmp_path,
        http_transport=httpx.MockTransport(handler),
        cloud_store=cloud_store,
    )
    edge = svc.registry.get_provider("edge")

    def fake_edge(text: str, voice_id: str, stop_event):
        edge_calls.append((text, voice_id))
        yield pcm

    edge.synthesize = fake_edge  # type: ignore[method-assign]
    return svc, google_calls, edge_calls


def _submit_and_wait(
    svc: TTSService, alias: str, text: str, message_id: str, *, timeout: float = 10.0
) -> dict:
    svc.handle_chat_event(_chat_event(f"!tts {alias} {text}", message_id))
    deadline = time.time() + timeout
    job = None
    while time.time() < deadline:
        job = next((item for item in svc.jobs_snapshot() if item["id"] == message_id), None)
        if job and job["status"] in ("playing", "done", "skipped", "error"):
            break
        time.sleep(0.02)
    assert job is not None and job["status"] in ("playing", "done"), job
    if job["status"] == "playing":
        svc.overlay_played(message_id)
    return dict(job)


def test_limit_warnings_cache_and_limit_fallback(tmp_path: Path) -> None:
    svc, google_calls, edge_calls = _make_service(
        tmp_path,
        google_limit=100,
        fallback_to_local=True,
        cache_enabled=True,
    )

    async def scenario() -> None:
        await svc.startup()
        try:
            alias = svc.registry.get_provider("google").catalog_entries()[0][0]
            svc.usage_store.add_chars("google", 75, 100)

            first = _submit_and_wait(svc, alias, "привет", "msg-1")
            assert first.get("fallback_from") is None
            assert len(google_calls) == 1
            assert svc.usage_store.snapshot("google", 100)["chars"] == 81
            assert svc.audio_cache.entries == 1

            second = _submit_and_wait(svc, alias, "привет", "msg-2")
            assert second.get("fallback_from") is None
            assert len(google_calls) == 1
            assert svc.usage_store.snapshot("google", 100)["chars"] == 81

            svc.usage_store.add_chars("google", 14, 100)
            third = _submit_and_wait(svc, alias, "здравствуйте", "msg-3")
            assert third.get("fallback_from") is None
            assert len(google_calls) == 2
            assert svc.usage_store.snapshot("google", 100)["chars"] == 107

            logs = [item["message"] for item in svc.ring_log.snapshot(300)]
            warn_80 = [line for line in logs if "[лимит]" in line and "80%" in line]
            warn_100 = [line for line in logs if "[лимит]" in line and "100%" in line]
            assert len(warn_80) == 1
            assert len(warn_100) == 1

            fourth = _submit_and_wait(svc, alias, "пока", "msg-4")
            assert fourth.get("fallback_reason") == "limit"
            assert fourth.get("fallback_from") == alias
            assert fourth.get("fallback_voice") == "edge_svetlana"
            assert len(google_calls) == 2
            assert len(edge_calls) == 1
            assert svc.usage_store.snapshot("google", 100)["chars"] == 107
            assert svc.stats["errors"] == 0

            cached = _submit_and_wait(svc, alias, "привет", "msg-5")
            assert cached.get("fallback_from") is None
            assert len(google_calls) == 2
            assert len(edge_calls) == 1

            svc.update_cache({"enabled": False})
            assert svc.audio_cache.entries == 0
            after_disable = _submit_and_wait(svc, alias, "привет", "msg-6")
            assert after_disable.get("fallback_reason") == "limit"
            assert len(google_calls) == 2
            assert len(edge_calls) == 2
            assert svc.stats["errors"] == 0
        finally:
            await svc.shutdown()

    asyncio.run(scenario())


def test_limit_without_fallback_warns_and_continues(tmp_path: Path) -> None:
    svc, google_calls, edge_calls = _make_service(
        tmp_path,
        google_limit=100,
        fallback_to_local=False,
        cache_enabled=False,
    )

    async def scenario() -> None:
        await svc.startup()
        try:
            alias = svc.registry.get_provider("google").catalog_entries()[0][0]
            svc.usage_store.add_chars("google", 120, 0)

            first = _submit_and_wait(svc, alias, "привет", "msg-1")
            assert first.get("fallback_from") is None
            assert len(google_calls) == 1
            assert len(edge_calls) == 0
            assert svc.usage_store.snapshot("google", 100)["chars"] == 126
            logs = [item["message"] for item in svc.ring_log.snapshot(300)]
            assert len([line for line in logs if "[лимит]" in line and "80%" in line]) == 1
            assert len([line for line in logs if "[лимит]" in line and "100%" in line]) == 1

            second = _submit_and_wait(svc, alias, "пока", "msg-2")
            assert second.get("fallback_from") is None
            assert len(google_calls) == 2
            assert len(edge_calls) == 0
            assert svc.stats["errors"] == 0
            logs_after = [item["message"] for item in svc.ring_log.snapshot(300)]
            assert len([line for line in logs_after if "[лимит]" in line and "100%" in line]) == 1
        finally:
            await svc.shutdown()

    asyncio.run(scenario())


def test_provider_snapshot_api_limit_reconcile_fallback_and_cache(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from tts_app.server import create_app

    svc, _google_calls, _edge_calls = _make_service(
        tmp_path,
        google_limit=1000,
        fallback_to_local=True,
        fallback_voice="edge_svetlana",
        cache_enabled=False,
    )
    svc.usage_store.add_chars("google", 900, 1000)
    assert svc.usage_store.snapshot("google", 1000)["warned_80"] is True

    with TestClient(create_app(svc), headers={"X-TTS-Token": svc.api_token}) as client:
        snapshot = client.get("/api/tts/providers").json()
        google_item = next(item for item in snapshot["providers"] if item["id"] == "google")
        assert google_item["character_billed"] is True
        assert google_item["monthly_char_limit"] == 1000
        assert google_item["usage"]["chars"] == 900
        assert google_item["usage"]["warned_80"] is True
        assert any(
            item["alias"] == "edge_svetlana" for item in snapshot["free_voices"]
        )
        assert snapshot["cache"]["enabled"] is False
        assert snapshot["cache"]["max_entries"] == 128

        raised = client.patch(
            "/api/tts/providers/google", json={"monthly_char_limit": 2000}
        )
        assert raised.status_code == 200, raised.text
        body = raised.json()
        assert body["monthly_char_limit"] == 2000
        assert body["usage"]["warned_80"] is False
        assert body["usage"]["warned_100"] is False

        invalid = client.patch(
            "/api/tts/providers/google", json={"monthly_char_limit": -1}
        )
        assert invalid.status_code in (400, 422)

        fallback = client.patch(
            "/api/tts/fallback", json={"to_local": True, "voice": "edge_svetlana"}
        )
        assert fallback.status_code == 200, fallback.text
        bad_fallback = client.patch(
            "/api/tts/fallback", json={"to_local": True, "voice": "edge_missing"}
        )
        assert bad_fallback.status_code == 400

        cache_on = client.patch("/api/tts/cache", json={"enabled": True})
        assert cache_on.status_code == 200, cache_on.text
        assert cache_on.json()["enabled"] is True
        cache_off = client.patch("/api/tts/cache", json={"enabled": False})
        assert cache_off.status_code == 200, cache_off.text
        assert cache_off.json()["enabled"] is False
