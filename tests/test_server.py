from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from helpers import requires_models

from tts_app.config import Config, ConfigStore
from tts_app.events import EventBus
from tts_app.hotkeys import parse_hotkey
from tts_app.server import create_app
from tts_app.service import TTSService
from tts_app.tts.audio_utils import OUTPUT_RATE, pcm16_duration


def make_service(tmp_path: Path) -> TTSService:
    store = ConfigStore(tmp_path / "config.json")
    store.save(Config(auto_start=False, channel="testchan"))
    return TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
    )


def make_client(svc: TTSService) -> TestClient:
    return TestClient(create_app(svc), headers={"X-TTS-Token": svc.api_token})


@requires_models
def test_api_status_config_users_and_voices(tmp_path: Path) -> None:
    svc = make_service(tmp_path)
    with make_client(svc) as client:
        status = client.get("/api/status").json()
        assert status["channel"] == "testchan"
        assert status["bot_state"] == "stopped"
        assert status["overlay_url"] == "http://127.0.0.1:52741/overlay"
        assert status["dock_url"] == "http://127.0.0.1:52741/dock"
        assert status["audio"]["volume"] == 100
        assert status["audio"]["muted"] is False

        cfg = client.get("/api/config").json()
        assert cfg["version"] == 2

        patched = client.patch(
            "/api/config",
            json={"command": "!say", "audio": {"output": "overlay"}, "cooldown": {"all": 3}},
        )
        assert patched.status_code == 200
        data = patched.json()
        assert data["command"] == "!say"
        assert data["audio"]["output"] == "overlay"
        assert data["cooldown"]["all"] == 3
        assert data["cooldown"]["whitelist"] == 5

        moved = client.patch("/api/config", json={"server_port": 53001})
        assert moved.status_code == 200
        moved_status = client.get("/api/status").json()
        assert moved_status["overlay_url"] == "http://127.0.0.1:53001/overlay"
        assert moved_status["dock_url"] == "http://127.0.0.1:53001/dock"
        assert client.patch("/api/config", json={"server_port": 52741}).status_code == 200

        bad = client.patch("/api/config", json={"server_port": 700000})
        assert bad.status_code == 422

        voices = client.get("/api/voices").json()
        assert voices["default"] == "f1"
        aliases = {v["alias"] for v in voices["voices"]}
        assert {"f1", "irina", "natasha"}.issubset(aliases)

        created = client.post(
            "/api/users",
            json={
                "nick": "Viewer",
                "level": "whitelist",
                "voice": "irina",
                "speak_nick": True,
                "no_command": False,
                "blocked": True,
            },
        )
        assert created.status_code == 200
        assert created.json()["nick"] == "viewer"
        assert created.json()["blocked"] is True
        users = client.get("/api/users").json()["users"]
        assert len(users) == 1 and users[0]["voice"] == "irina"
        assert users[0]["blocked"] is True
        deleted = client.delete("/api/users/viewer")
        assert deleted.json()["ok"] is True
        assert client.get("/api/users").json()["users"] == []

        unknown_voice = client.post("/api/users", json={"nick": "x", "voice": "nope"})
        assert unknown_voice.status_code == 400

        svc.users.mark_chatter_seen("OldChatter", now=10.0)
        svc.users.mark_chatter_seen("RecentChatter", now=20.0)
        assert client.get("/api/chatters?limit=1").json()["chatters"] == ["recentchatter"]
        assert client.get("/api/chatters").json()["chatters"] == [
            "recentchatter",
            "oldchatter",
        ]

        devices = client.get("/api/audio/devices").json()
        assert devices["output"] == "overlay"
        assert isinstance(devices["devices"], list)

        logs = client.get("/api/logs").json()["logs"]
        assert isinstance(logs, list) and len(logs) >= 1

        overlay = client.get("/overlay")
        assert overlay.status_code == 200

        start = client.post("/api/bot/start")
        assert start.status_code == 400  # не заданы данные приложения Twitch
        assert start.json()["detail"]


def test_audio_state_endpoint_does_not_stop_bot_and_publishes_status(
    tmp_path: Path, monkeypatch
) -> None:
    svc = make_service(tmp_path)
    stopped: list[str] = []

    async def fail_stop() -> None:
        stopped.append("stop")

    monkeypatch.setattr(svc, "stop_bot", fail_stop)
    with make_client(svc) as client:
        response = client.post("/api/audio/state", json={"volume": 25, "muted": True})
        assert response.status_code == 200
        data = response.json()
        assert data["audio"]["volume"] == 25
        assert data["audio"]["muted"] is True
        assert data["dock_url"].endswith("/dock")
        assert stopped == []
        assert client.post("/api/audio/state", json={"volume": -1}).status_code == 422
        assert client.post("/api/audio/state", json={"volume": 101}).status_code == 422
        assert svc.audio_state() == {"volume": 25, "muted": True}


@requires_models
def test_voice_test_endpoint_returns_wav(tmp_path: Path) -> None:
    svc = make_service(tmp_path)
    with make_client(svc) as client:
        response = client.post("/api/voices/test", json={"voice": "natasha", "text": "Привет"})
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("audio/wav")
        assert response.content[:4] == b"RIFF"
        assert pcm16_duration(response.content[44:], OUTPUT_RATE) > 0.2
        bad = client.post("/api/voices/test", json={"voice": "nope", "text": "Привет"})
        assert bad.status_code == 400

        test_logs = [item["message"] for item in svc.ring_log.snapshot(100)]
        assert any(
            "[тест]" in line and "natasha" in line and "синтез" in line and "обработка" in line
            for line in test_logs
        )


@requires_models
def test_voice_test_logs_bypass_flag(tmp_path: Path) -> None:
    svc = make_service(tmp_path)
    with make_client(svc) as client:
        response = client.post(
            "/api/voices/test",
            json={"voice": "natasha", "text": "Привет", "bypass_processing": True},
        )
        assert response.status_code == 200
    test_logs = [item["message"] for item in svc.ring_log.snapshot(100)]
    assert any("[тест]" in line and "без обработки" in line for line in test_logs)


@requires_models
def test_audio_fx_processing_bypass_and_test_endpoint(tmp_path: Path) -> None:
    import numpy as np

    svc = make_service(tmp_path)
    samples = (np.sin(np.linspace(0, 2 * np.pi * 200, 24000, endpoint=False)) * 0.05 * 32767).astype("<i2")
    pcm = samples.tobytes()
    assert svc._process_audio(pcm) == pcm  # по умолчанию обработка выключена
    assert svc._process_audio(pcm, bypass=True) == pcm

    with make_client(svc) as client:
        patched = client.patch("/api/config", json={"audio_fx": {"enabled": True, "preset": "clean"}})
        assert patched.status_code == 200
        assert patched.json()["audio_fx"] == {"enabled": True, "preset": "clean"}
        assert svc._process_audio(pcm, bypass=True) == pcm
        assert svc._process_audio(pcm) != pcm

        processed = client.post("/api/voices/test", json={"voice": "natasha", "text": "Привет, проверка."})
        bypassed = client.post(
            "/api/voices/test",
            json={"voice": "natasha", "text": "Привет, проверка.", "bypass_processing": True},
        )
        assert processed.status_code == 200
        assert bypassed.status_code == 200
        assert processed.content[:4] == b"RIFF" and bypassed.content[:4] == b"RIFF"
        assert processed.content != bypassed.content

        bad = client.patch("/api/config", json={"audio_fx": {"preset": "nope"}})
        assert bad.status_code == 422


def test_window_show_endpoint(tmp_path: Path) -> None:
    svc = make_service(tmp_path)
    with make_client(svc) as client:
        assert client.post("/api/window/show").status_code == 503
        calls: list[int] = []

        def show() -> bool:
            calls.append(1)
            return True

        svc.on_show_window = show
        response = client.post("/api/window/show")
        assert response.status_code == 200
        assert response.json() == {"ok": True}
        assert calls == [1]

        svc.on_show_window = lambda: False
        assert client.post("/api/window/show").status_code == 503

        def fail() -> bool:
            raise RuntimeError("internal secret detail")

        svc.on_show_window = fail
        hidden = client.post("/api/window/show")
        assert hidden.status_code == 503
        assert hidden.json() == {"ok": False, "detail": "не удалось показать окно"}
        assert "internal secret detail" not in hidden.text
        assert client.post("/api/overlay/started", json={"job_id": "missing"}).json() == {"ok": True}


def test_show_existing_window_calls_local_endpoint_without_proxy(monkeypatch) -> None:
    from tts_app import desktop

    captured: dict = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"ok": True}

    class FakeClient:
        def __init__(self, **kwargs):
            captured["kwargs"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url: str, headers=None):
            captured["url"] = url
            captured["headers"] = headers
            return FakeResponse()

    monkeypatch.setattr("httpx.Client", FakeClient)
    assert desktop._show_existing_window(52741, "tok-123") is True
    assert captured["url"] == "http://127.0.0.1:52741/api/window/show"
    assert captured["headers"] == {"X-TTS-Token": "tok-123"}
    assert captured["kwargs"]["trust_env"] is False
    assert desktop._show_existing_window(52741, "") is False


def test_parse_hotkey() -> None:
    assert parse_hotkey("kp_5") == (0x4000, 0x65)
    mods, vk = parse_hotkey("ctrl+alt+k")
    assert vk == ord("K")
    assert mods & 0x0001 and mods & 0x0002 and mods & 0x4000
    assert parse_hotkey("") is None
    assert parse_hotkey("ctrl+неизвестно") is None
