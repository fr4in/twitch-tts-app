from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from tts_app.config import Config, ConfigStore, public_config_dict
from tts_app.events import EventBus
from tts_app.secrets import (
    decrypt_secret,
    encrypt_secret,
    is_encrypted,
    load_or_create_api_token,
    mask_secrets,
    read_api_token,
)
from tts_app.server import create_app
from tts_app.service import TTSService
from tts_app.tts.providers import CloudTtsStore, ProviderSettings
from tts_app.tts.providers.base import CloudProvider
from tts_app.twitch.auth import REQUIRED_SCOPES, TokenManager, TokenStore


def test_dpapi_roundtrip_plaintext_and_corrupt() -> None:
    encrypted = encrypt_secret("super-secret-value-123")
    if os.name == "nt":
        assert encrypted.startswith("dpapi:")
        assert "super-secret-value-123" not in encrypted
    assert is_encrypted(encrypted) is (os.name == "nt")
    assert decrypt_secret(encrypted) == "super-secret-value-123"
    # Идемпотентность: повторное шифрование не ломает значение.
    assert decrypt_secret(encrypt_secret(encrypted)) == "super-secret-value-123"
    # Старый plaintext читается как есть.
    assert decrypt_secret("legacy-plain-secret") == "legacy-plain-secret"
    assert decrypt_secret("") == ""
    # Повреждённый/чужой шифротекст не роняет приложение, а считается незаданным.
    assert decrypt_secret("dpapi:AAAA") == ""


def test_mask_secrets_hides_tokens_and_keys() -> None:
    source = (
        "PASS oauth:secret-token-abcdef123456 "
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload "
        "api_key=sk-cloud-secret-999 client_secret=shh-secret "
        "https://example/?access_token=query-secret&x=1 dpapi:QUJDREVGRw=="
    )
    masked = mask_secrets(source)
    for secret in (
        "secret-token-abcdef123456",
        "eyJhbGciOiJIUzI1NiJ9",
        "sk-cloud-secret-999",
        "shh-secret",
        "query-secret",
        "QUJDREVGRw==",
    ):
        assert secret not in masked
    assert "***" in masked


def test_token_store_encrypts_on_disk_and_migrates_plaintext(tmp_path: Path) -> None:
    path = tmp_path / "tokens.json"
    store = TokenStore(path)
    store.save(
        {
            "access_token": "access-secret-123",
            "refresh_token": "refresh-secret-456",
            "login": "tester",
            "scopes": ["user:read:chat", "chat:read"],
        }
    )
    raw = path.read_text(encoding="utf-8")
    assert "access-secret-123" not in raw
    assert "refresh-secret-456" not in raw
    if os.name == "nt":
        assert "dpapi:" in raw
    loaded = store.load()
    assert loaded["access_token"] == "access-secret-123"
    assert loaded["refresh_token"] == "refresh-secret-456"

    # Миграция старого plaintext-файла: читается и сразу переписывается зашифрованным.
    path.write_text(
        json.dumps(
            {
                "access_token": "old-access-111",
                "refresh_token": "old-refresh-222",
                "scopes": ["user:read:chat", "chat:read"],
            }
        ),
        encoding="utf-8",
    )
    migrated = store.load()
    assert migrated["access_token"] == "old-access-111"
    if os.name == "nt":
        assert "old-access-111" not in path.read_text(encoding="utf-8")


def test_cloud_store_encrypts_keys_and_migrates_plaintext(tmp_path: Path) -> None:
    path = tmp_path / "cloud_tts.json"
    store = CloudTtsStore(path)
    store.update_provider("fish", {"enabled": True, "api_key": "sk-fish-secret-123"})
    raw = path.read_text(encoding="utf-8")
    assert "sk-fish-secret-123" not in raw
    assert store.get().providers["fish"].api_key == "sk-fish-secret-123"

    # Старый plaintext-ключ мигрирует при загрузке.
    path.write_text(
        json.dumps({"providers": {"fish": {"enabled": True, "api_key": "sk-legacy-999"}}}),
        encoding="utf-8",
    )
    legacy = CloudTtsStore(path)
    assert legacy.get().providers["fish"].api_key == "sk-legacy-999"
    if os.name == "nt":
        assert "sk-legacy-999" not in path.read_text(encoding="utf-8")


def test_config_secret_encrypted_and_hidden_from_public_dict(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    store = ConfigStore(path)
    store.update({"twitch_client_id": "cid", "twitch_client_secret": "cs-secret-xyz"})
    raw = path.read_text(encoding="utf-8")
    assert "cs-secret-xyz" not in raw
    cfg = store.get()
    assert cfg.twitch_client_secret == "cs-secret-xyz"

    public = public_config_dict(cfg)
    assert public["twitch_client_secret"] == ""
    assert public["twitch_client_secret_set"] is True
    assert "cs-secret-xyz" not in json.dumps(public)

    # Повторная загрузка расшифровывает секрет.
    assert ConfigStore(path).get().twitch_client_secret == "cs-secret-xyz"


def test_api_token_persisted_and_readable(tmp_path: Path) -> None:
    path = tmp_path / "api_token"
    token = load_or_create_api_token(path)
    assert len(token) >= 24
    assert read_api_token(path) == token
    # В файле токен не лежит открытым текстом (на Windows — DPAPI).
    if os.name == "nt":
        assert token not in path.read_text(encoding="utf-8")
    assert load_or_create_api_token(path) == token


def _make_service(tmp_path: Path) -> TTSService:
    store = ConfigStore(tmp_path / "config.json")
    store.save(Config(auto_start=False, channel="testchan", twitch_client_id="cid", twitch_client_secret="cs-secret-xyz"))
    return TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
    )


def test_local_api_requires_cookie_or_header_and_hides_secret(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    app = create_app(svc)
    with TestClient(app) as client:
        # Без токена/куки API закрыт.
        assert client.get("/api/status").status_code == 401
        assert client.post("/api/skip").status_code == 401
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
        assert client.get("/openapi.json").status_code == 404
        assert client.get("/index.html").status_code == 200
        assert client.get("/some/spa/route").status_code == 200
        assert client.get("/missing.txt").status_code == 404
        assert client.get("/..%2fconfig.json").status_code == 404

        # Загрузка панели выдаёт HttpOnly SameSite=Strict cookie.
        page = client.get("/")
        assert page.status_code == 200
        assert page.headers.get("cache-control") == "no-store, max-age=0"
        assert "tts_session" in client.cookies
        assert page.headers.get("x-content-type-options") == "nosniff"
        assert page.headers.get("referrer-policy") == "no-referrer"
        assert page.headers.get("x-frame-options") == "DENY"
        csp = page.headers.get("content-security-policy", "")
        assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp

        # С cookie API доступен.
        status = client.get("/api/status")
        assert status.status_code == 200 and status.json()["channel"] == "testchan"

        # Секрет Twitch не возвращается, но сохраняется, если поле пустое.
        cfg = client.get("/api/config").json()
        assert cfg["twitch_client_secret"] == ""
        assert cfg["twitch_client_secret_set"] is True
        assert "cs-secret-xyz" not in json.dumps(cfg)
        patched = client.patch(
            "/api/config",
            json={"command": "!say", "twitch_client_secret": "", "twitch_client_secret_set": True},
        )
        assert patched.status_code == 200
        assert patched.json()["command"] == "!say"
        assert svc.store.get().twitch_client_secret == "cs-secret-xyz"

        # Новый секрет заменяет старый и тоже не возвращается.
        patched2 = client.patch("/api/config", json={"twitch_client_secret": "new-secret-777"})
        assert patched2.status_code == 200
        assert "new-secret-777" not in patched2.text
        assert svc.store.get().twitch_client_secret == "new-secret-777"

        # Заголовок X-TTS-Token тоже принимается.
        assert client.get("/api/status", headers={"X-TTS-Token": svc.api_token}).status_code == 200

    # Overlay: страница ставит cookie, CSP разрешает inline-скрипт.
    with TestClient(app) as client:
        overlay = client.get("/overlay")
        assert overlay.status_code == 200
        assert "tts_session" in client.cookies
        assert "unsafe-inline" in overlay.headers.get("content-security-policy", "")
        started = client.post("/api/overlay/started", json={"job_id": "x" * 200})
        assert started.status_code == 422


def test_dock_route_and_audio_state_under_local_guard(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    app = create_app(svc)
    with TestClient(app) as client:
        # GET /dock, как и /overlay, отдаёт страницу, ставит HttpOnly cookie и не кэшируется.
        page = client.get("/dock")
        assert page.status_code == 200
        assert page.headers.get("cache-control") == "no-store, max-age=0"
        assert "tts_session" in client.cookies
        csp = page.headers.get("content-security-policy", "")
        assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
        assert page.headers.get("x-frame-options") == "DENY"

        # С полученной cookie действие со звуком доступно.
        changed = client.post("/api/audio/state", json={"volume": 40, "muted": True})
        assert changed.status_code == 200
        assert changed.json()["audio"]["volume"] == 40
        assert changed.json()["audio"]["muted"] is True

    with TestClient(app) as anon:
        # Без токена/куки POST /api/audio/state закрыт local_guard.
        assert anon.post("/api/audio/state", json={"muted": True}).status_code == 401
        assert anon.post("/api/audio/state", json={"volume": 50}).status_code == 401

        # С токеном доступно, диапазон громкости валидируется.
        ok = anon.post(
            "/api/audio/state",
            json={"volume": 35, "muted": False},
            headers={"X-TTS-Token": svc.api_token},
        )
        assert ok.status_code == 200
        assert ok.json()["audio"]["volume"] == 35
        assert ok.json()["audio"]["muted"] is False
        bad = anon.post(
            "/api/audio/state",
            json={"volume": 101},
            headers={"X-TTS-Token": svc.api_token},
        )
        assert bad.status_code == 422
    svc.users.close()


def test_api_config_validation_does_not_echo_invalid_input(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    secret = "cs-very-secret-input-123"
    with TestClient(create_app(svc), headers={"X-TTS-Token": svc.api_token}) as client:
        response = client.patch("/api/config", json={"server_port": secret})
        assert response.status_code == 422
        assert secret not in response.text
    svc.users.close()


def test_api_voice_test_hides_unexpected_exception(tmp_path: Path, monkeypatch) -> None:
    svc = _make_service(tmp_path)

    def boom(*_args, **_kwargs):
        raise RuntimeError("internal-exception-secret-xyz")

    monkeypatch.setattr(svc, "synthesize_test", boom)
    with TestClient(create_app(svc), headers={"X-TTS-Token": svc.api_token}) as client:
        response = client.post("/api/voices/test", json={"voice": "f1", "text": "привет"})
        assert response.status_code == 500
        assert "internal-exception-secret-xyz" not in response.text
        assert "подробности" in response.json()["detail"].lower()
    svc.users.close()


def test_api_auth_start_does_not_open_unsafe_verification_uri(tmp_path: Path, monkeypatch) -> None:
    import tts_app.server as server_module

    svc = _make_service(tmp_path)
    opened: list[str] = []
    monkeypatch.setattr(server_module.webbrowser, "open", lambda url: opened.append(url))

    async def fake_start_auth() -> dict:
        return {
            "state": "waiting",
            "message": "подтвердите вход",
            "user_code": "ABCD-EFGH",
            "verification_uri": "javascript:alert(1)",
            "login": "",
            "mode": "public",
        }

    monkeypatch.setattr(svc, "start_auth", fake_start_auth)
    with TestClient(create_app(svc), headers={"X-TTS-Token": svc.api_token}) as client:
        response = client.post("/api/auth/start")
        assert response.status_code == 200
    time.sleep(0.05)
    assert opened == []

    async def fake_safe_auth() -> dict:
        return {
            "state": "waiting",
            "message": "подтвердите вход",
            "user_code": "ABCD-EFGH",
            "verification_uri": "https://www.twitch.tv/activate",
            "login": "",
            "mode": "public",
        }

    monkeypatch.setattr(svc, "start_auth", fake_safe_auth)
    with TestClient(create_app(svc), headers={"X-TTS-Token": svc.api_token}) as client:
        assert client.post("/api/auth/start").status_code == 200
    deadline = time.time() + 1.0
    while not opened and time.time() < deadline:
        time.sleep(0.01)
    assert opened == ["https://www.twitch.tv/activate"]
    svc.users.close()


def test_cloud_store_repairs_broken_json_and_keeps_other_providers(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "cloud_tts.json"
    path.write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        broken = CloudTtsStore(path)
    assert broken.get().providers["fish"].api_key == ""
    backups = list(tmp_path.glob("cloud_tts.json.broken-*"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == "{not json"
    assert "не читается" in caplog.text

    caplog.clear()
    path.write_text(
        json.dumps(
            {
                "fallback_to_local": True,
                "providers": {
                    "fish": {"enabled": True, "api_key": "sk-fish-good-123"},
                    "azure": {"enabled": True, "api_key": "sk-azure-good-456", "region": "bad region!"},
                },
            }
        ),
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING):
        repaired = CloudTtsStore(path)
    data = repaired.get()
    assert data.providers["fish"].enabled is True
    assert data.providers["fish"].api_key == "sk-fish-good-123"
    assert data.providers["azure"].enabled is False
    assert data.providers["azure"].api_key == ""
    assert "повреждены" in caplog.text
    assert len(list(tmp_path.glob("cloud_tts.json.broken-*"))) == 2
    # После починки файл читается без новых предупреждений и ключ Fish сохранён.
    reloaded = CloudTtsStore(path)
    assert reloaded.get().providers["fish"].api_key == "sk-fish-good-123"


def test_token_store_backs_up_broken_json(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "tokens.json"
    path.write_text("{broken", encoding="utf-8")
    store = TokenStore(path)
    with caplog.at_level(logging.WARNING):
        assert store.load() == {}
    backups = list(tmp_path.glob("tokens.json.broken-*"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == "{broken"
    assert "не удалось прочитать" in caplog.text


class _DummyProvider(CloudProvider):
    provider_id = "dummy"
    display_name = "Dummy"

    def _probe_health(self) -> dict:
        return {"ok": True, "message": "ok"}


def test_provider_request_streams_and_rejects_oversized_response(tmp_path: Path, monkeypatch) -> None:
    import tts_app.tts.providers.base as base_module

    monkeypatch.setattr(base_module, "MAX_AUDIO_BYTES", 32)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ok":
            return httpx.Response(200, content=b"x" * 16)
        if request.url.path == "/declared":
            return httpx.Response(200, headers={"content-length": "64"}, content=b"x" * 64)
        # Заголовок меньше лимита, но фактическое тело больше — ловим по счётчику.
        return httpx.Response(200, headers={"content-length": "8"}, content=b"x" * 64)

    provider = _DummyProvider(tmp_path, transport=httpx.MockTransport(handler))
    ok = provider._request("GET", "https://example.test/ok", headers={})
    assert ok.error is None and ok.content == b"x" * 16

    declared = provider._request("GET", "https://example.test/declared", headers={})
    assert declared.error and "большой" in declared.error

    streamed = provider._request("GET", "https://example.test/streamed", headers={})
    assert streamed.error and "большой" in streamed.error


def test_api_hotkey_validation_allows_legacy_unchanged_but_blocks_new_bare_keys(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    svc.store.update({"hotkeys": {"enabled": False, "start": "a", "stop": "", "skip": ""}})
    with TestClient(create_app(svc), headers={"X-TTS-Token": svc.api_token}) as client:
        # Старое значение "a" не блокирует сохранение других настроек.
        unchanged = client.patch(
            "/api/config",
            json={
                "command": "!say",
                "hotkeys": {"enabled": False, "start": "a", "stop": "", "skip": ""},
            },
        )
        assert unchanged.status_code == 200
        assert unchanged.json()["command"] == "!say"

        # Новую одиночную печатную клавишу назначить нельзя.
        changed = client.patch(
            "/api/config", json={"hotkeys": {"start": "b", "stop": "", "skip": ""}}
        )
        assert changed.status_code == 422
        assert "модификатор" in changed.json()["detail"]

        # Включить хоткеи со старой одиночной клавишей тоже нельзя.
        enable_legacy = client.patch(
            "/api/config",
            json={"hotkeys": {"enabled": True, "start": "a", "stop": "", "skip": ""}},
        )
        assert enable_legacy.status_code == 422
        assert "модификатор" in enable_legacy.json()["detail"]

        # Корректные сочетания сохраняются.
        valid = client.patch(
            "/api/config",
            json={
                "hotkeys": {
                    "enabled": True,
                    "start": "ctrl+alt+k",
                    "stop": "kp_6",
                    "skip": "f9",
                }
            },
        )
        assert valid.status_code == 200
        saved = svc.store.get().hotkeys
        assert saved.enabled is True
        assert saved.start == "ctrl+alt+k" and saved.stop == "kp_6" and saved.skip == "f9"
    svc.users.close()


def test_token_manager_serializes_refresh_and_caches_validation(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.save(
        {
            "access_token": "access-ok",
            "refresh_token": "refresh-ok",
            "expires_at": time.time() + 3600,
            "login": "tester",
            "scopes": REQUIRED_SCOPES,
        }
    )
    tm = TokenManager(store, "cid", "secret")
    calls = {"validate": 0, "refresh": 0}

    async def fake_validate(token: str) -> dict:
        calls["validate"] += 1
        await asyncio.sleep(0.02)
        return {
            "client_id": "cid",
            "user_id": "1",
            "login": "tester",
            "scopes": list(REQUIRED_SCOPES),
            "expires_in": 3600,
        }

    async def fake_refresh(data: dict) -> dict:
        calls["refresh"] += 1
        await asyncio.sleep(0.02)
        updated = dict(data, access_token="access-new", expires_at=time.time() + 3600)
        store.save(updated)
        return updated

    tm._validate = fake_validate  # type: ignore[method-assign]

    async def scenario_valid() -> None:
        await asyncio.gather(*(tm.ensure_valid() for _ in range(5)))

    asyncio.run(scenario_valid())
    assert calls["validate"] == 1  # кэш + блокировка: один /validate на всех
    assert calls["refresh"] == 0

    # Истёкший токен: параллельные вызовы делают ровно один refresh.
    store.save(
        {
            "access_token": "old-access",
            "refresh_token": "refresh-ok",
            "expires_at": time.time() - 10,
            "login": "tester",
            "scopes": REQUIRED_SCOPES,
        }
    )
    tm2 = TokenManager(store, "cid", "secret")
    tm2._refresh = fake_refresh  # type: ignore[method-assign]
    tm2._validate = fake_validate  # type: ignore[method-assign]

    async def scenario_expired() -> None:
        await asyncio.gather(*(tm2.ensure_valid() for _ in range(5)))

    asyncio.run(scenario_expired())
    assert calls["refresh"] == 1


def test_chat_queue_is_bounded_drops_oldest_and_logs(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)

    async def scenario() -> None:
        svc._chat_queue = asyncio.Queue(maxsize=2)
        for index in range(3):
            svc._on_twitch_chat_event({"message_id": f"m{index}", "chatter_user_login": "v"})
        assert svc._chat_queue.qsize() == 2
        first = svc._chat_queue.get_nowait()
        assert first[1]["message_id"] == "m1"  # самое старое (m0) отброшено
        logs = [item["message"] for item in svc.ring_log.snapshot(50)]
        assert any("очередь событий переполнена" in line for line in logs)
        svc._chat_queue = None

    asyncio.run(scenario())
    svc.users.close()


def test_fish_rejects_oversized_stream(monkeypatch, tmp_path: Path) -> None:
    import threading

    import httpx

    from tts_app.tts.providers import FishProvider, ProviderError
    from tts_app.tts.providers import fish as fish_module

    monkeypatch.setattr(fish_module, "MAX_AUDIO_BYTES", 32)
    provider = FishProvider(
        tmp_path,
        httpx.MockTransport(lambda request: httpx.Response(200, content=b"\x00\x00" * 100)),
    )
    provider.configure(ProviderSettings(enabled=True, api_key="sk-test-secret-123"))
    provider.add_voice("Вася", "7f92f8afb8ec43bf81429cc1c9199cb1")
    with pytest.raises(ProviderError, match="слишком большой"):
        list(provider.synthesize("Привет", "7f92f8afb8ec43bf81429cc1c9199cb1", threading.Event()))
