from __future__ import annotations

import asyncio
import hashlib
import io
import json
import time
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from tts_app import updater
from tts_app.config import Config, ConfigStore
from tts_app.events import EventBus
from tts_app.server import create_app
from tts_app.service import TTSService
from tts_app.updater import (
    UpdateError,
    UpdateManager,
    download_and_stage,
    fetch_manifest,
    is_newer,
    parse_version,
)


def make_update_zip(*, top_folder: bool = False, extra: tuple[str, bytes] | None = None) -> bytes:
    buffer = io.BytesIO()
    prefix = "TwitchTTS/" if top_folder else ""
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{prefix}TwitchTTS.exe", b"MZ-new-exe")
        archive.writestr(f"{prefix}_internal/runtime.txt", b"runtime")
        if extra is not None:
            archive.writestr(extra[0], extra[1])
    return buffer.getvalue()


def manifest(version: str, sha256: str, *, url: str = "https://example.test/update.zip", **extra) -> dict:
    data = {
        "version": version,
        "url": url,
        "sha256": sha256,
        "size": 0,
        "notes_ru": "Исправления и улучшения",
        "notes_en": "Fixes and improvements",
    }
    data.update(extra)
    return data


def test_updater_script_refreshes_release_extras() -> None:
    assert "install_models.ps1" in updater.UPDATER_SCRIPT
    assert "MODELS.txt" in updater.UPDATER_SCRIPT
    assert "LICENSE" in updater.UPDATER_SCRIPT


def test_loopback_urls_bypass_system_proxy() -> None:
    assert updater.is_loopback_url("http://127.0.0.1:52798/update.json")
    assert updater.is_loopback_url("http://localhost:8000/update.json")
    assert updater.is_loopback_url("http://[::1]:8000/update.json")
    assert not updater.is_loopback_url("https://raw.githubusercontent.com/fr4in/twitch-tts-app/main/update.json")


def test_version_parse_and_compare() -> None:
    assert parse_version("0.2.0") == (0, 2, 0)
    assert parse_version("v1.10.3") == (1, 10, 3)
    assert is_newer("0.3.0", "0.2.1")
    assert not is_newer("0.2.1", "0.2.1")
    assert not is_newer("0.2.0", "0.2.1")
    with pytest.raises(UpdateError):
        parse_version("2026.12")


def test_manifest_fetch_and_validation() -> None:
    zip_bytes = make_update_zip()
    sha = hashlib.sha256(zip_bytes).hexdigest()
    body = json.dumps(manifest("0.3.0", sha)).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/update.json"
        return httpx.Response(200, content=body)

    info = fetch_manifest("https://example.test/update.json", transport=httpx.MockTransport(handler))
    assert info.version == "0.3.0" and info.sha256 == sha and info.notes_ru

    bad_url_body = json.dumps(manifest("0.3.0", sha, url="http://example.test/update.zip")).encode()
    with pytest.raises(UpdateError):
        fetch_manifest(
            "https://example.test/update.json",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, content=bad_url_body)),
        )
    with pytest.raises(UpdateError):
        fetch_manifest(
            "https://example.test/update.json",
            transport=httpx.MockTransport(lambda request: httpx.Response(500, text="boom")),
        )


def test_download_and_extract_update(tmp_path: Path) -> None:
    zip_bytes = make_update_zip()
    sha = hashlib.sha256(zip_bytes).hexdigest()
    info = updater.manifest_from_dict(manifest("0.3.0", sha, size=len(zip_bytes)))

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/update.zip"
        return httpx.Response(200, content=zip_bytes)

    progress: list[tuple[int, int]] = []
    stage = download_and_stage(
        info,
        tmp_path / "updates",
        transport=httpx.MockTransport(handler),
        progress=lambda downloaded, total: progress.append((downloaded, total)),
    )
    assert (stage / "TwitchTTS.exe").read_bytes() == b"MZ-new-exe"
    assert (stage / "_internal" / "runtime.txt").read_bytes() == b"runtime"
    assert progress and progress[-1][0] == len(zip_bytes)

    # Архив с вложенной папкой TwitchTTS/ тоже поддерживается.
    folder_zip = make_update_zip(top_folder=True)
    folder_info = updater.manifest_from_dict(
        manifest("0.3.1", hashlib.sha256(folder_zip).hexdigest())
    )
    stage2 = download_and_stage(
        folder_info,
        tmp_path / "updates",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=folder_zip)),
    )
    assert (stage2 / "TwitchTTS.exe").is_file()


def test_download_rejects_bad_checksum_and_unsafe_paths(tmp_path: Path) -> None:
    zip_bytes = make_update_zip()
    bad_info = updater.manifest_from_dict(manifest("0.3.0", "0" * 64))
    with pytest.raises(UpdateError, match="контрольная сумма"):
        download_and_stage(
            bad_info,
            tmp_path / "updates",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, content=zip_bytes)),
        )

    unsafe_zip = make_update_zip(extra=("../evil.txt", b"x"))
    unsafe_info = updater.manifest_from_dict(
        manifest("0.3.0", hashlib.sha256(unsafe_zip).hexdigest())
    )
    with pytest.raises(UpdateError, match="недопустимый путь"):
        download_and_stage(
            unsafe_info,
            tmp_path / "updates",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, content=unsafe_zip)),
        )

    missing_exe_zip = io.BytesIO()
    with zipfile.ZipFile(missing_exe_zip, "w") as archive:
        archive.writestr("readme.txt", "no exe")
    missing_info = updater.manifest_from_dict(
        manifest("0.3.0", hashlib.sha256(missing_exe_zip.getvalue()).hexdigest())
    )
    with pytest.raises(UpdateError, match="TwitchTTS.exe"):
        download_and_stage(
            missing_info,
            tmp_path / "updates",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, content=missing_exe_zip.getvalue())
            ),
        )


def test_update_manager_check_download_install_flow(tmp_path: Path) -> None:
    zip_bytes = make_update_zip()
    sha = hashlib.sha256(zip_bytes).hexdigest()
    manifest_body = json.dumps(manifest("0.3.0", sha, size=len(zip_bytes))).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/update.json":
            return httpx.Response(200, content=manifest_body)
        if request.url.path == "/update.zip":
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    launched: list[dict] = []

    def fake_launcher(script_path, staging, target, **kwargs):
        launched.append(
            {
                "script": script_path,
                "staging": staging,
                "target": target,
                **kwargs,
            }
        )

    states: list[dict] = []
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    manager = UpdateManager(
        current_version="0.2.1",
        manifest_url="https://example.test/update.json",
        transport=httpx.MockTransport(handler),
        install_dir=app_dir,
        updates_dir=tmp_path / "updates",
        frozen=True,
        on_state=states.append,
        launcher=fake_launcher,
    )

    checking = manager.check(background=False)
    assert checking["state"] == "available"
    assert checking["latest_version"] == "0.3.0"
    assert checking["notes_ru"] == "Исправления и улучшения"
    assert checking["can_install"] is False

    downloading = manager.download(background=False)
    assert downloading["state"] == "ready"
    assert downloading["progress"] == 100.0
    assert downloading["can_install"] is True
    assert states and states[-1]["state"] == "ready"

    quit_calls: list[bool] = []
    installing = manager.install(on_quit=lambda: quit_calls.append(True))
    assert installing["state"] == "installing"
    assert len(launched) == 1
    call = launched[0]
    assert call["script"].is_file()
    assert call["staging"].name in ("stage", "TwitchTTS")
    assert call["target"] == app_dir
    assert call["exe_name"] == "TwitchTTS.exe"
    assert call["wait_pid"] > 0
    time.sleep(1.0)
    assert quit_calls == [True]


def test_update_manager_up_to_date_and_errors(tmp_path: Path) -> None:
    up_to_date = UpdateManager(
        current_version="0.3.0",
        manifest_url="https://example.test/update.json",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=manifest("0.3.0", "0" * 64))
        ),
        updates_dir=tmp_path / "updates",
        frozen=False,
    )
    assert up_to_date.check(background=False)["state"] == "up_to_date"
    assert up_to_date.status()["install_supported"] is False
    with pytest.raises(UpdateError, match="нет доступного"):
        up_to_date.download(background=False)

    broken = UpdateManager(
        current_version="0.2.0",
        manifest_url="https://example.test/update.json",
        transport=httpx.MockTransport(lambda request: httpx.Response(503)),
        updates_dir=tmp_path / "updates",
        frozen=False,
    )
    state = broken.check(background=False)
    assert state["state"] == "error" and "503" in state["message"]

    missing_url = UpdateManager(
        current_version="0.2.0",
        manifest_url="https://example.test/update.json",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=manifest("0.3.0", "0" * 64, url=""))
        ),
        updates_dir=tmp_path / "updates",
        frozen=False,
    )
    state = missing_url.check(background=False)
    assert state["state"] == "error" and "ссылки" in state["message"]


def test_updates_api_endpoints(tmp_path: Path) -> None:
    zip_bytes = make_update_zip()
    sha = hashlib.sha256(zip_bytes).hexdigest()
    manifest_body = json.dumps(manifest("0.3.0", sha)).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/update.json":
            return httpx.Response(200, content=manifest_body)
        return httpx.Response(200, content=zip_bytes)

    manager = UpdateManager(
        current_version="0.2.1",
        manifest_url="https://example.test/update.json",
        transport=httpx.MockTransport(handler),
        updates_dir=tmp_path / "updates",
        frozen=False,
    )
    store = ConfigStore(tmp_path / "config.json")
    store.save(Config(auto_start=False, channel="testchan"))
    svc = TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
        update_manager=manager,
    )
    manager.check(background=False)
    with TestClient(create_app(svc), headers={"X-TTS-Token": svc.api_token}) as client:
        status = client.get("/api/updates").json()
        assert status["state"] == "available" and status["latest_version"] == "0.3.0"
        assert client.post("/api/updates/install").status_code == 400
        # Проверка через API запускает фоновый поток; дождёмся смены состояния.
        started = client.post("/api/updates/check")
        assert started.status_code == 200
        deadline = time.time() + 3.0
        while time.time() < deadline:
            current = client.get("/api/updates").json()
            if current["state"] == "available":
                break
            time.sleep(0.02)
        assert client.get("/api/updates").json()["state"] == "available"
        dismissed = client.post("/api/updates/dismiss")
        assert dismissed.status_code == 200 and dismissed.json()["state"] == "available"
        assert client.get("/api/config").json()["updates"] == {
            "auto_check": True,
            "auto_install": False,
        }

    cfg = store.get()
    assert cfg.updates.auto_check is True
    assert cfg.updates.auto_install is False
    updated = store.update({"updates": {"auto_check": False, "auto_install": True}})
    assert updated.updates.auto_check is False
    assert updated.updates.auto_install is True


def test_download_retry_after_transient_error(tmp_path: Path) -> None:
    zip_bytes = make_update_zip()
    sha = hashlib.sha256(zip_bytes).hexdigest()
    manifest_body = json.dumps(manifest("0.3.0", sha, size=len(zip_bytes))).encode("utf-8")
    download_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal download_calls
        if request.url.path == "/update.json":
            return httpx.Response(200, content=manifest_body)
        download_calls += 1
        if download_calls == 1:
            return httpx.Response(503)
        return httpx.Response(200, content=zip_bytes)

    manager = UpdateManager(
        current_version="0.2.0",
        manifest_url="https://example.test/update.json",
        transport=httpx.MockTransport(handler),
        updates_dir=tmp_path / "updates",
        frozen=False,
    )
    assert manager.check(background=False)["state"] == "available"
    failed = manager.download(background=False)
    assert failed["state"] == "error"
    retried = manager.download(background=False)
    assert retried["state"] == "ready"
    assert download_calls == 2


def test_auto_install_downloads_in_background_and_installs_on_exit(tmp_path: Path) -> None:
    from tts_app.desktop import _install_ready_update_on_exit

    zip_bytes = make_update_zip()
    sha = hashlib.sha256(zip_bytes).hexdigest()
    manifest_body = json.dumps(manifest("0.3.0", sha, size=len(zip_bytes))).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/update.json":
            return httpx.Response(200, content=manifest_body)
        if request.url.path == "/update.zip":
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    launched: list[dict] = []

    def fake_launcher(script_path, staging, target, **kwargs):
        launched.append({"script": script_path, "staging": staging, "target": target, **kwargs})

    app_dir = tmp_path / "app"
    app_dir.mkdir()
    manager = UpdateManager(
        current_version="0.2.0",
        manifest_url="https://example.test/update.json",
        transport=httpx.MockTransport(handler),
        install_dir=app_dir,
        updates_dir=tmp_path / "updates",
        frozen=True,
        launcher=fake_launcher,
    )
    store = ConfigStore(tmp_path / "config.json")
    store.save(
        Config(
            auto_start=False,
            channel="testchan",
            updates={"auto_check": True, "auto_install": True},
        )
    )
    svc = TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
        update_manager=manager,
    )
    try:
        manager.check(background=False)
        deadline = time.time() + 3.0
        while time.time() < deadline and manager.status()["state"] != "ready":
            time.sleep(0.02)
        assert manager.status()["state"] == "ready"
        assert launched == []
        _install_ready_update_on_exit(svc)
        assert len(launched) == 1
        assert manager.status()["state"] == "installing"
        assert launched[0]["target"] == app_dir
    finally:
        svc.users.close()


def test_deferred_autostart_waits_for_update_decision(tmp_path: Path, monkeypatch) -> None:
    store = ConfigStore(tmp_path / "config.json")
    store.save(Config(auto_start=True, channel="testchan"))
    svc = TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
    )
    svc.defer_autostart_for_updates = True
    started: list[bool] = []

    async def fake_start_bot() -> None:
        started.append(True)
        svc.bot_state = "connected"

    monkeypatch.setattr(svc, "start_bot", fake_start_bot)
    monkeypatch.setattr(
        svc.token_store,
        "info",
        lambda _client_id: {
            "authorized": True,
            "login": "testchan",
            "user_id": "1",
            "scopes": [],
            "required_scopes": [],
            "extra_scopes": [],
            "expires_at": None,
            "refresh_issued_at": None,
            "has_tokens": True,
            "client_bound": True,
            "client_mismatch": False,
            "client_missing": False,
        },
    )

    async def scenario() -> None:
        await svc.startup()
        try:
            assert svc._autostart_waiting_for_update is True
            assert started == []
            # Доступное обновление ждёт решения пользователя.
            svc._on_update_state({"state": "available", "latest_version": "0.3.0"})
            await asyncio.sleep(0.05)
            assert started == []
            svc.dismiss_update_prompt()
            deadline = time.time() + 2.0
            while time.time() < deadline and not started:
                await asyncio.sleep(0.02)
            assert started == [True]
        finally:
            await svc.shutdown()

    asyncio.run(scenario())

    # Ошибка проверки/актуальная версия не блокируют автозапуск.
    store2 = ConfigStore(tmp_path / "config2.json")
    store2.save(Config(auto_start=True, channel="testchan"))
    svc2 = TTSService(
        config_path=tmp_path / "config2.json",
        db_path=tmp_path / "tts2.db",
        tokens_path=tmp_path / "tokens2.json",
        logs_dir=tmp_path / "logs2",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
    )
    svc2.defer_autostart_for_updates = True
    started2: list[bool] = []

    async def fake_start_bot2() -> None:
        started2.append(True)
        svc2.bot_state = "connected"

    monkeypatch.setattr(svc2, "start_bot", fake_start_bot2)
    monkeypatch.setattr(
        svc2.token_store,
        "info",
        lambda _client_id: {
            "authorized": True,
            "login": "testchan",
            "user_id": "1",
            "scopes": [],
            "required_scopes": [],
            "extra_scopes": [],
            "expires_at": None,
            "refresh_issued_at": None,
            "has_tokens": True,
            "client_bound": True,
            "client_mismatch": False,
            "client_missing": False,
        },
    )

    async def scenario2() -> None:
        await svc2.startup()
        try:
            assert svc2._autostart_waiting_for_update is True
            svc2._on_update_state({"state": "error", "message": "нет сети"})
            deadline = time.time() + 2.0
            while time.time() < deadline and not started2:
                await asyncio.sleep(0.02)
            assert started2 == [True]
        finally:
            await svc2.shutdown()

    asyncio.run(scenario2())
