from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from tts_app.config import DEFAULT_TWITCH_CLIENT_ID, Config, ConfigStore, public_config_dict
from tts_app.events import EventBus
from tts_app.server import create_app
from tts_app.service import REFRESH_KEEPALIVE_AGE, TTSService
from tts_app.twitch import auth as auth_module
from tts_app.twitch.auth import (
    REQUIRED_SCOPES,
    AuthError,
    DeviceCodeFlow,
    NetworkError,
    TokenManager,
    TokenStore,
)


def _form(request: httpx.Request) -> dict[str, str]:
    parsed = parse_qs(request.content.decode("utf-8"), keep_blank_values=True)
    return {key: values[0] for key, values in parsed.items()}


class FakeTwitch:
    def __init__(
        self,
        *,
        client_id: str = "cid",
        scopes: list[str] | None = None,
        token_responses: list[Any] | None = None,
        device_response: dict[str, Any] | None = None,
        validate_response: dict[str, Any] | None = None,
        interval: float = 0.01,
    ):
        self.client_id = client_id
        self.scopes = list(scopes if scopes is not None else REQUIRED_SCOPES)
        self.interval = interval
        self.device_response = device_response
        self.validate_response = validate_response
        self.token_responses: list[Any] = list(token_responses or [])
        self.requests: list[dict[str, Any]] = []
        self.device_calls = 0
        self.token_calls = 0
        self.validate_calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        form = _form(request) if request.content else {}
        self.requests.append(
            {
                "method": request.method,
                "path": path,
                "form": form,
                "authorization": request.headers.get("authorization", ""),
            }
        )
        if path == "/oauth2/device":
            self.device_calls += 1
            if self.device_response is not None:
                return httpx.Response(200, json=self.device_response)
            return httpx.Response(
                200,
                json={
                    "device_code": "device-secret-code",
                    "user_code": "ABCD-EFGH",
                    "verification_uri": "https://www.twitch.tv/activate?device-code=ABCD-EFGH",
                    "interval": self.interval,
                    "expires_in": 60,
                },
            )
        if path == "/oauth2/token":
            self.token_calls += 1
            if self.token_responses:
                response = self.token_responses.pop(0)
                if callable(response):
                    response = response(request)
                if isinstance(response, Exception):
                    raise response
                if isinstance(response, tuple):
                    status, payload = response
                    return httpx.Response(status, json=payload)
                return httpx.Response(200, json=response)
            return httpx.Response(200, json={"access_token": "access-ok", "refresh_token": "refresh-ok", "expires_in": 3600})
        if path == "/oauth2/validate":
            self.validate_calls += 1
            if self.validate_response is not None:
                return httpx.Response(200, json=self.validate_response)
            return httpx.Response(
                200,
                json={
                    "client_id": self.client_id,
                    "login": "tester",
                    "user_id": "42",
                    "scopes": self.scopes,
                    "expires_in": 3600,
                },
            )
        return httpx.Response(404, json={"message": "not found"})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def forms(self, path: str) -> list[dict[str, str]]:
        return [item["form"] for item in self.requests if item["path"] == path]


async def _wait_finished(flow: DeviceCodeFlow, timeout: float = 3.0) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout
    while not flow._finished and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.005)
    assert flow._finished, f"flow did not finish: {flow.status_dict()}"
    # Даём колбэку/сохранению шанс выполниться.
    await asyncio.sleep(0)
    return flow.status_dict()


def _ok_token(access: str = "access-ok", refresh: str = "refresh-ok") -> tuple[int, dict[str, Any]]:
    return 200, {"access_token": access, "refresh_token": refresh, "expires_in": 3600}


@pytest.mark.parametrize(
    "uri",
    [
        "http://www.twitch.tv/activate",
        "https://evil.example/activate",
        "https://www.twitch.tv.evil.example/activate",
        "javascript:alert(1)",
        "https://user:pass@www.twitch.tv/activate",
    ],
)
def test_device_flow_rejects_unsafe_verification_uri(tmp_path: Path, uri: str) -> None:
    fake = FakeTwitch(
        device_response={
            "device_code": "device-secret-code",
            "user_code": "ABCD-EFGH",
            "verification_uri": uri,
            "interval": 0.01,
            "expires_in": 60,
        }
    )
    flow = DeviceCodeFlow(TokenStore(tmp_path / "tokens.json"), "cid", transport=fake.transport())
    with pytest.raises(AuthError, match="ссылк"):
        asyncio.run(flow.start())

    # Пустой/отсутствующий URI тоже не принимается.
    fake2 = FakeTwitch(
        device_response={
            "device_code": "device-secret-code",
            "user_code": "ABCD-EFGH",
            "verification_uri": "",
            "interval": 0.01,
            "expires_in": 60,
        }
    )
    flow2 = DeviceCodeFlow(TokenStore(tmp_path / "tokens2.json"), "cid", transport=fake2.transport())
    with pytest.raises(AuthError, match="неполный"):
        asyncio.run(flow2.start())


def test_default_config_uses_public_client_and_has_no_oauth_port(tmp_path: Path) -> None:
    cfg = Config()
    assert cfg.twitch_client_id == DEFAULT_TWITCH_CLIENT_ID == "ygcckbrf7xfdmd12gwh2uxcyrn7r1h"
    assert cfg.twitch_client_secret == ""
    assert not hasattr(cfg, "oauth_port")
    assert cfg.version == 2

    # Пустой Client ID из старого config.json заменяется публичным приложением проекта.
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"version": 2, "channel": "test", "oauth_port": 3001, "twitch_client_id": ""}),
        encoding="utf-8",
    )
    loaded = ConfigStore(path).get()
    assert loaded.twitch_client_id == DEFAULT_TWITCH_CLIENT_ID
    assert not hasattr(loaded, "oauth_port")
    public = public_config_dict(loaded)
    assert "oauth_port" not in public
    assert public["twitch_client_id"] == DEFAULT_TWITCH_CLIENT_ID


def test_device_flow_public_success_requests_and_token_storage(tmp_path: Path) -> None:
    fake = FakeTwitch(
        client_id="public-cid",
        token_responses=[
            (400, {"status": 400, "message": "authorization_pending"}),
            (400, {"status": 400, "message": "authorization_pending"}),
            _ok_token(),
        ],
    )
    store = TokenStore(tmp_path / "tokens.json")
    finished: list[dict[str, Any]] = []
    flow = DeviceCodeFlow(
        store,
        "public-cid",
        "",
        on_finished=finished.append,
        transport=fake.transport(),
    )

    async def scenario() -> None:
        status = await flow.start()
        assert status["state"] == "waiting"
        assert status["user_code"] == "ABCD-EFGH"
        assert status["verification_uri"].startswith("https://www.twitch.tv/activate")
        assert status["mode"] == "public"
        assert store.info("public-cid")["authorized"] is False

        final = await _wait_finished(flow)
        assert final["state"] == "done"
        assert final["login"] == "tester"
        assert final["user_code"] == ""
        assert final["verification_uri"] == ""
        assert finished and finished[0]["state"] == "done"
        await asyncio.sleep(0)

    asyncio.run(scenario())

    device_forms = fake.forms("/oauth2/device")
    assert device_forms == [{"client_id": "public-cid", "scopes": "user:read:chat chat:read"}]
    token_forms = fake.forms("/oauth2/token")
    assert len(token_forms) == 3
    for form in token_forms:
        assert form["client_id"] == "public-cid"
        assert form["device_code"] == "device-secret-code"
        assert form["grant_type"] == "urn:ietf:params:oauth:grant-type:device_code"
        assert "client_secret" not in form
    validate = [item for item in fake.requests if item["path"] == "/oauth2/validate"]
    assert validate and validate[0]["authorization"] == "OAuth access-ok"

    info = store.info("public-cid")
    assert info["authorized"] is True
    assert info["login"] == "tester"
    assert info["client_bound"] is True
    assert info["client_mismatch"] is False
    loaded = store.load()
    assert loaded["client_id"] == "public-cid"
    assert loaded["refresh_token"] == "refresh-ok"
    assert loaded["refresh_issued_at"] > 0
    if os.name == "nt":
        raw = (tmp_path / "tokens.json").read_text(encoding="utf-8")
        assert "access-ok" not in raw and "refresh-ok" not in raw
    # Токен привязан к Client ID: для другого приложения он не считается авторизацией.
    other = store.info("another-client")
    assert other["authorized"] is False
    assert other["client_mismatch"] is True


def test_device_flow_slow_down_increases_interval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth_module, "SLOW_DOWN_STEP", 0.01)
    fake = FakeTwitch(
        token_responses=[
            (400, {"status": 400, "message": "slow_down"}),
            (400, {"status": 400, "message": "authorization_pending"}),
            _ok_token(),
        ],
        interval=0.005,
    )
    store = TokenStore(tmp_path / "tokens.json")
    flow = DeviceCodeFlow(store, "cid", "", transport=fake.transport())

    async def scenario() -> None:
        await flow.start()
        final = await _wait_finished(flow)
        assert final["state"] == "done"
        assert flow._interval == pytest.approx(0.015)

    asyncio.run(scenario())
    assert fake.token_calls == 3


def test_device_flow_confidential_uses_secret_and_never_leaks_it(tmp_path: Path) -> None:
    secret = "conf-secret-very-private"
    fake = FakeTwitch(
        client_id="conf-cid",
        token_responses=[_ok_token()],
    )
    store = TokenStore(tmp_path / "tokens.json")
    logs: list[str] = []
    flow = DeviceCodeFlow(
        store,
        "conf-cid",
        secret,
        log_fn=logs.append,
        transport=fake.transport(),
    )

    async def scenario() -> None:
        status = await flow.start()
        assert status["mode"] == "confidential"
        assert secret not in json.dumps(status)
        final = await _wait_finished(flow)
        assert final["state"] == "done"
        assert secret not in json.dumps(final)

    asyncio.run(scenario())
    # На /oauth2/device секрет не нужен; на обмене кода — обязателен.
    assert "client_secret" not in fake.forms("/oauth2/device")[0]
    token_forms = fake.forms("/oauth2/token")
    assert token_forms and all(form.get("client_secret") == secret for form in token_forms)
    assert all(secret not in line for line in logs)
    assert store.info("conf-cid")["authorized"] is True


@pytest.mark.parametrize(
    ("error_payload", "expected_fragment"),
    [
        ({"status": 400, "message": "access_denied"}, "отклонён"),
        ({"status": 400, "message": "expired_token"}, "истёк"),
        ({"status": 400, "error": "access_denied"}, "отклонён"),
    ],
)
def test_device_flow_terminal_errors_clear_code_and_save_nothing(
    tmp_path: Path,
    error_payload: dict[str, Any],
    expected_fragment: str,
) -> None:
    fake = FakeTwitch(token_responses=[(400, error_payload)])
    store = TokenStore(tmp_path / "tokens.json")
    finished: list[dict[str, Any]] = []
    flow = DeviceCodeFlow(store, "cid", "", on_finished=finished.append, transport=fake.transport())

    async def scenario() -> None:
        await flow.start()
        final = await _wait_finished(flow)
        assert final["state"] == "failed"
        assert expected_fragment in final["message"]
        assert final["user_code"] == ""
        assert final["verification_uri"] == ""
        assert finished and finished[0]["state"] == "failed"

    asyncio.run(scenario())
    assert store.load() == {}
    assert store.info("cid")["authorized"] is False


def test_device_flow_expires_by_timeout(tmp_path: Path) -> None:
    fake = FakeTwitch(
        token_responses=[(400, {"status": 400, "message": "authorization_pending"})] * 50,
        interval=0.02,
    )
    transport = fake.transport()
    store = TokenStore(tmp_path / "tokens.json")
    flow = DeviceCodeFlow(store, "cid", "", transport=transport)

    async def scenario() -> None:
        await flow.start()
        # Уменьшаем срок жизни кода после start(), чтобы не ждать 30 минут.
        flow._expires_at = time.monotonic() + 0.06
        final = await _wait_finished(flow)
        assert final["state"] == "failed"
        assert "истёк" in final["message"]
        assert final["user_code"] == ""

    asyncio.run(scenario())
    assert store.load() == {}


def test_device_flow_cancel_stops_polling(tmp_path: Path) -> None:
    fake = FakeTwitch(
        token_responses=[(400, {"status": 400, "message": "authorization_pending"})] * 100,
        interval=0.05,
    )
    store = TokenStore(tmp_path / "tokens.json")
    finished: list[dict[str, Any]] = []
    flow = DeviceCodeFlow(store, "cid", "", on_finished=finished.append, transport=fake.transport())

    async def scenario() -> None:
        await flow.start()
        await asyncio.sleep(0.02)
        await flow.stop()
        assert flow.status_dict()["state"] == "idle"
        assert flow.status_dict()["user_code"] == ""
        calls_after_cancel = fake.token_calls
        await asyncio.sleep(0.12)
        assert fake.token_calls == calls_after_cancel
        assert finished == []

    asyncio.run(scenario())
    assert store.load() == {}


@pytest.mark.parametrize(
    "validate_patch",
    [
        {"scopes": ["user:read:chat"]},
        {"client_id": "another-client"},
    ],
)
def test_device_flow_rejects_wrong_validation(tmp_path: Path, validate_patch: dict[str, Any]) -> None:
    base = {
        "client_id": "cid",
        "login": "tester",
        "user_id": "42",
        "scopes": list(REQUIRED_SCOPES),
        "expires_in": 3600,
    }
    base.update(validate_patch)
    fake = FakeTwitch(token_responses=[_ok_token()], validate_response=base)
    store = TokenStore(tmp_path / "tokens.json")
    flow = DeviceCodeFlow(store, "cid", "", transport=fake.transport())

    async def scenario() -> None:
        await flow.start()
        final = await _wait_finished(flow)
        assert final["state"] == "failed"
        assert final["user_code"] == ""

    asyncio.run(scenario())
    assert store.load() == {}


def test_device_flow_requires_refresh_token(tmp_path: Path) -> None:
    fake = FakeTwitch(token_responses=[(200, {"access_token": "access-only", "expires_in": 3600})])
    store = TokenStore(tmp_path / "tokens.json")
    flow = DeviceCodeFlow(store, "cid", "", transport=fake.transport())

    async def scenario() -> None:
        await flow.start()
        final = await _wait_finished(flow)
        assert final["state"] == "failed"
        assert "refresh_token" in final["message"]

    asyncio.run(scenario())
    assert store.load() == {}


def test_device_flow_retries_transient_network_error(tmp_path: Path) -> None:
    fake = FakeTwitch(
        token_responses=[
            lambda request: httpx.ConnectError("network down", request=request),
            (400, {"status": 400, "message": "authorization_pending"}),
            _ok_token(),
        ],
    )
    store = TokenStore(tmp_path / "tokens.json")
    logs: list[str] = []
    flow = DeviceCodeFlow(store, "cid", "", log_fn=logs.append, transport=fake.transport())

    async def scenario() -> None:
        await flow.start()
        final = await _wait_finished(flow)
        assert final["state"] == "done"

    asyncio.run(scenario())
    assert fake.token_calls == 3
    assert any("нет связи" in line for line in logs)
    assert store.info("cid")["authorized"] is True


def test_device_flow_start_errors_do_not_echo_secret(tmp_path: Path) -> None:
    secret = "secret-should-not-appear"
    fake = FakeTwitch(client_id="cid")
    fake.device_response = None
    original = fake.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/device":
            return httpx.Response(400, json={"status": 400, "message": "invalid client"})
        return original(request)

    flow = DeviceCodeFlow(
        TokenStore(tmp_path / "tokens.json"),
        "cid",
        secret,
        transport=httpx.MockTransport(handler),
    )

    async def scenario() -> None:
        with pytest.raises(AuthError) as exc:
            await flow.start()
        assert "invalid client" in str(exc.value)
        assert secret not in str(exc.value)
        assert flow.status_dict()["state"] == "idle"

    asyncio.run(scenario())


def test_token_manager_refresh_public_and_confidential_rotation(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.save(
        {
            "access_token": "old-access",
            "refresh_token": "old-refresh",
            "expires_at": time.time() + 3600,
            "client_id": "cid",
            "scopes": REQUIRED_SCOPES,
        }
    )
    fake = FakeTwitch(
        client_id="cid",
        token_responses=[
            _ok_token("new-access-1", "new-refresh-1"),
        ],
    )
    public = TokenManager(store, "cid", "", transport=fake.transport())

    async def scenario_public() -> None:
        updated = await public.force_refresh()
        assert updated["refresh_token"] == "new-refresh-1"
        assert updated["client_id"] == "cid"

    asyncio.run(scenario_public())
    forms = fake.forms("/oauth2/token")
    assert forms[0]["grant_type"] == "refresh_token"
    assert forms[0]["refresh_token"] == "old-refresh"
    assert "client_secret" not in forms[0]
    assert store.load()["refresh_token"] == "new-refresh-1"
    assert store.info("cid")["authorized"] is True

    # Конфиденциальный клиент передаёт секрет и сохраняет ротацию refresh-токена.
    secret = "conf-secret-123"
    store.save(
        {
            "access_token": "old-access",
            "refresh_token": "old-refresh-2",
            "expires_at": time.time() + 3600,
            "client_id": "cid",
            "scopes": REQUIRED_SCOPES,
        }
    )
    fake2 = FakeTwitch(token_responses=[_ok_token("new-access-2", "new-refresh-2")])
    confidential = TokenManager(store, "cid", secret, transport=fake2.transport())

    async def scenario_confidential() -> None:
        await confidential.force_refresh()

    asyncio.run(scenario_confidential())
    form = fake2.forms("/oauth2/token")[0]
    assert form["client_secret"] == secret
    assert store.load()["refresh_token"] == "new-refresh-2"


def test_token_manager_refresh_error_and_rotation_saved_before_validate(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.save(
        {
            "access_token": "old-access",
            "refresh_token": "old-refresh",
            "expires_at": time.time() + 3600,
            "client_id": "cid",
            "scopes": REQUIRED_SCOPES,
        }
    )
    rejected = FakeTwitch(token_responses=[(400, {"status": 400, "message": "Invalid refresh token"})])
    tm = TokenManager(store, "cid", "", transport=rejected.transport())

    async def scenario_rejected() -> None:
        with pytest.raises(AuthError, match="войдите с Twitch заново"):
            await tm.force_refresh()

    asyncio.run(scenario_rejected())
    assert store.load() == {}  # протухший refresh больше не считается авторизацией
    store.save(
        {
            "access_token": "old-access",
            "refresh_token": "old-refresh",
            "expires_at": time.time() + 3600,
            "client_id": "cid",
            "scopes": REQUIRED_SCOPES,
        }
    )

    # Если /validate упал по сети после успешного refresh, новый refresh уже сохранён.
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(
                200, json={"access_token": "access-rotated", "refresh_token": "refresh-rotated", "expires_in": 3600}
            )
        raise httpx.ConnectError("network down", request=request)

    tm2 = TokenManager(store, "cid", "", transport=httpx.MockTransport(handler))

    async def scenario_network() -> None:
        with pytest.raises(NetworkError):
            await tm2.force_refresh()

    asyncio.run(scenario_network())
    saved = store.load()
    assert saved["refresh_token"] == "refresh-rotated"
    assert saved["access_token"] == "access-rotated"


def test_token_manager_rejects_other_client_and_legacy_mismatch(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.save(
        {
            "access_token": "access",
            "refresh_token": "refresh",
            "expires_at": time.time() + 3600,
            "client_id": "other-cid",
            "scopes": REQUIRED_SCOPES,
        }
    )
    tm = TokenManager(store, "cid", "", transport=FakeTwitch().transport())

    async def scenario_stored_mismatch() -> None:
        with pytest.raises(AuthError, match="другого приложения"):
            await tm.ensure_valid()

    asyncio.run(scenario_stored_mismatch())

    # Старый токен без client_id проверяется через /validate и получает привязку.
    store.save(
        {
            "access_token": "legacy-access",
            "refresh_token": "legacy-refresh",
            "expires_at": time.time() + 3600,
            "scopes": REQUIRED_SCOPES,
        }
    )
    fake_ok = FakeTwitch(client_id="cid")
    tm_ok = TokenManager(store, "cid", "", transport=fake_ok.transport())

    async def scenario_legacy_ok() -> None:
        data = await tm_ok.ensure_valid()
        assert data["client_id"] == "cid"
        assert store.info("cid")["authorized"] is True

    asyncio.run(scenario_legacy_ok())

    store.save(
        {
            "access_token": "legacy-access",
            "refresh_token": "legacy-refresh",
            "expires_at": time.time() + 3600,
            "scopes": REQUIRED_SCOPES,
        }
    )
    fake_other = FakeTwitch(client_id="other-cid")
    tm_other = TokenManager(store, "cid", "", transport=fake_other.transport())

    async def scenario_legacy_other() -> None:
        with pytest.raises(AuthError, match="другого приложения"):
            await tm_other.ensure_valid()

    asyncio.run(scenario_legacy_other())


def _make_service(
    tmp_path: Path,
    *,
    transport: httpx.AsyncBaseTransport,
    config: Config | None = None,
) -> TTSService:
    store = ConfigStore(tmp_path / "config.json")
    store.save(config or Config(auto_start=False, channel="testchan"))
    return TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
        auth_transport=transport,
    )


def test_auth_api_public_flow_cancel_and_browser_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeTwitch(
        client_id=DEFAULT_TWITCH_CLIENT_ID,
        token_responses=[
            (400, {"status": 400, "message": "authorization_pending"}),
            _ok_token(),
        ],
        interval=0.4,
    )
    svc = _make_service(tmp_path, transport=fake.transport())
    opened: list[str] = []
    monkeypatch.setattr("tts_app.server.webbrowser.open", lambda url: opened.append(url) or True)
    app = create_app(svc)
    with TestClient(app, headers={"X-TTS-Token": svc.api_token}) as client:
        status = client.get("/api/auth/status").json()
        assert status["tokens"]["authorized"] is False
        assert status["client_id"] == DEFAULT_TWITCH_CLIENT_ID
        assert status["default_client_id"] == DEFAULT_TWITCH_CLIENT_ID
        assert status["client_mode"] == "public"
        assert status["client_configured"] is True
        assert "redirect_uri" not in status

        started = client.post("/api/auth/start")
        assert started.status_code == 200
        flow = started.json()["flow"]
        assert flow["state"] == "waiting"
        assert flow["user_code"] == "ABCD-EFGH"
        assert flow["verification_uri"].startswith("https://www.twitch.tv/activate")
        assert flow["mode"] == "public"
        assert opened and opened[0] == flow["verification_uri"]
        assert fake.device_calls == 1

        # Повторный старт во время ожидания не запрашивает новый код.
        again = client.post("/api/auth/start")
        assert again.status_code == 200
        assert again.json()["flow"]["user_code"] == "ABCD-EFGH"
        assert fake.device_calls == 1

        deadline = time.time() + 3.0
        data: dict[str, Any] = {}
        while time.time() < deadline:
            data = client.get("/api/auth/status").json()
            if data["flow"]["state"] == "done":
                break
            time.sleep(0.01)
        assert data["flow"]["state"] == "done"
        assert data["tokens"]["authorized"] is True
        assert data["tokens"]["login"] == "tester"
        assert svc.store.get().twitch_client_id == DEFAULT_TWITCH_CLIENT_ID
        assert svc.token_store.load()["client_id"] == DEFAULT_TWITCH_CLIENT_ID
    svc.users.close()


def test_auth_api_confidential_cancel_and_config_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeTwitch(
        client_id="custom-cid",
        token_responses=[(400, {"status": 400, "message": "authorization_pending"})] * 100,
        interval=0.05,
    )
    svc = _make_service(
        tmp_path,
        transport=fake.transport(),
        config=Config(auto_start=False, channel="testchan", twitch_client_id="custom-cid", twitch_client_secret="cs-secret-xyz"),
    )
    opened: list[str] = []
    monkeypatch.setattr("tts_app.server.webbrowser.open", lambda url: opened.append(url) or True)
    app = create_app(svc)
    with TestClient(app, headers={"X-TTS-Token": svc.api_token}) as client:
        status = client.get("/api/auth/status").json()
        assert status["client_mode"] == "confidential"
        assert status["client_id"] == "custom-cid"
        assert "cs-secret-xyz" not in json.dumps(status)

        started = client.post("/api/auth/start").json()
        assert started["flow"]["mode"] == "confidential"
        assert started["flow"]["state"] == "waiting"
        assert "cs-secret-xyz" not in json.dumps(started)

        # Смена Client ID отменяет активный вход и сбрасывает его код.
        patched = client.patch("/api/config", json={"twitch_client_id": "another-cid"})
        assert patched.status_code == 200
        auth = client.get("/api/auth/status").json()
        assert auth["flow"]["state"] == "idle"
        assert auth["flow"]["user_code"] == ""
        assert auth["client_id"] == "another-cid"
        assert auth["client_mode"] == "confidential"
        # Секрет из конфиденциального приложения не возвращается и не теряется.
        assert patched.json()["twitch_client_secret"] == ""
        assert patched.json()["twitch_client_secret_set"] is True
        assert svc.store.get().twitch_client_secret == "cs-secret-xyz"

        # Начинаем новый вход уже под новым приложением и отменяем его кнопкой.
        started2 = client.post("/api/auth/start")
        assert started2.status_code == 200
        assert started2.json()["flow"]["state"] == "waiting"
        cancelled = client.post("/api/auth/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["flow"]["state"] == "idle"
        assert cancelled.json()["flow"]["user_code"] == ""

        # Явное удаление секрета возвращает публичный режим; пустой секрет без флага — сохраняет.
        preserved = client.patch("/api/config", json={"twitch_client_secret": ""})
        assert preserved.status_code == 200
        assert svc.store.get().twitch_client_secret == "cs-secret-xyz"
        cleared = client.patch("/api/config", json={"twitch_client_secret_clear": True})
        assert cleared.status_code == 200
        assert cleared.json()["twitch_client_secret_set"] is False
        assert svc.store.get().twitch_client_secret == ""
        assert client.get("/api/auth/status").json()["client_mode"] == "public"
    svc.users.close()


def _save_authorized_token(
    svc: TTSService,
    *,
    client_id: str = DEFAULT_TWITCH_CLIENT_ID,
    age_seconds: float,
    access: str = "old-access",
    refresh: str = "old-refresh",
) -> None:
    now = time.time()
    svc.token_store.save(
        {
            "access_token": access,
            "refresh_token": refresh,
            "expires_at": now + 3600,
            "user_id": "42",
            "login": "tester",
            "scopes": list(REQUIRED_SCOPES),
            "client_id": client_id,
            "refresh_issued_at": now - age_seconds,
            "updated_at": now - age_seconds,
        }
    )


def test_keepalive_refreshes_due_public_token_when_bot_stopped(tmp_path: Path) -> None:
    fake = FakeTwitch(
        client_id=DEFAULT_TWITCH_CLIENT_ID,
        token_responses=[_ok_token("new-access", "new-refresh")],
    )
    svc = _make_service(tmp_path, transport=fake.transport())
    _save_authorized_token(svc, age_seconds=REFRESH_KEEPALIVE_AGE + 3600)

    async def scenario() -> bool:
        return await svc.refresh_token_if_due()

    assert asyncio.run(scenario()) is True
    saved = svc.token_store.load()
    assert saved["access_token"] == "new-access"
    assert saved["refresh_token"] == "new-refresh"
    assert saved["refresh_issued_at"] > time.time() - 60
    assert svc.token_store.info(DEFAULT_TWITCH_CLIENT_ID)["authorized"] is True
    forms = fake.forms("/oauth2/token")
    assert len(forms) == 1
    assert forms[0]["grant_type"] == "refresh_token"
    assert forms[0]["refresh_token"] == "old-refresh"
    assert forms[0]["client_id"] == DEFAULT_TWITCH_CLIENT_ID
    assert "client_secret" not in forms[0]
    svc.users.close()


def test_keepalive_skips_fresh_token_and_uses_secret_for_confidential(tmp_path: Path) -> None:
    fake_fresh = FakeTwitch(client_id=DEFAULT_TWITCH_CLIENT_ID)
    svc_fresh = _make_service(tmp_path / "fresh", transport=fake_fresh.transport())
    _save_authorized_token(svc_fresh, age_seconds=3600)

    async def scenario_fresh() -> bool:
        return await svc_fresh.refresh_token_if_due()

    assert asyncio.run(scenario_fresh()) is False
    assert fake_fresh.token_calls == 0
    svc_fresh.users.close()

    secret = "conf-secret-keepalive"
    fake_conf = FakeTwitch(client_id="custom-cid", token_responses=[_ok_token("new-access", "new-refresh")])
    svc_conf = _make_service(
        tmp_path / "conf",
        transport=fake_conf.transport(),
        config=Config(
            auto_start=False,
            channel="testchan",
            twitch_client_id="custom-cid",
            twitch_client_secret=secret,
        ),
    )
    _save_authorized_token(
        svc_conf,
        client_id="custom-cid",
        age_seconds=REFRESH_KEEPALIVE_AGE + 60,
    )

    async def scenario_conf() -> bool:
        return await svc_conf.refresh_token_if_due()

    assert asyncio.run(scenario_conf()) is True
    forms = fake_conf.forms("/oauth2/token")
    assert forms and forms[0]["client_secret"] == secret
    assert svc_conf.token_store.load()["refresh_token"] == "new-refresh"
    svc_conf.users.close()


def test_keepalive_network_error_keeps_tokens_and_invalid_refresh_clears(tmp_path: Path) -> None:
    fake = FakeTwitch(
        client_id=DEFAULT_TWITCH_CLIENT_ID,
        token_responses=[
            lambda request: httpx.ConnectError("network down", request=request),
            (400, {"status": 400, "message": "Invalid refresh token"}),
        ],
    )
    svc = _make_service(tmp_path, transport=fake.transport())
    _save_authorized_token(svc, age_seconds=REFRESH_KEEPALIVE_AGE + 60)

    async def scenario() -> bool:
        return await svc.refresh_token_if_due()

    # Сначала сеть: токены остаются на месте.
    assert asyncio.run(scenario()) is False
    assert svc.token_store.load()["refresh_token"] == "old-refresh"
    assert svc.token_store.info(DEFAULT_TWITCH_CLIENT_ID)["authorized"] is True
    # Потом Twitch отверг refresh: токены очищены, панель попросит войти заново.
    assert asyncio.run(scenario()) is False
    assert fake.token_calls == 2
    assert svc.token_store.load() == {}
    assert svc.token_store.info(DEFAULT_TWITCH_CLIENT_ID)["authorized"] is False
    svc.users.close()


def test_keepalive_task_runs_on_startup_for_idle_tray_app(tmp_path: Path) -> None:
    fake = FakeTwitch(
        client_id=DEFAULT_TWITCH_CLIENT_ID,
        token_responses=[_ok_token("new-access", "new-refresh")],
    )
    svc = _make_service(tmp_path, transport=fake.transport())
    _save_authorized_token(svc, age_seconds=REFRESH_KEEPALIVE_AGE + 60)
    app = create_app(svc)
    with TestClient(app, headers={"X-TTS-Token": svc.api_token}):
        deadline = time.time() + 3.0
        while fake.token_calls == 0 and time.time() < deadline:
            time.sleep(0.01)
        assert fake.token_calls == 1
        assert svc.token_store.load()["refresh_token"] == "new-refresh"
        assert svc._token_keepalive_task is not None and not svc._token_keepalive_task.done()
    # При остановке фоновая задача корректно отменяется.
    assert svc._token_keepalive_task is None


def test_keepalive_does_not_run_while_awaiting_login(tmp_path: Path) -> None:
    fake = FakeTwitch(client_id=DEFAULT_TWITCH_CLIENT_ID, token_responses=[_ok_token()])
    svc = _make_service(tmp_path, transport=fake.transport())
    _save_authorized_token(svc, age_seconds=REFRESH_KEEPALIVE_AGE + 60)
    svc._oauth_flow = type("FakeFlow", (), {"status": {"state": "waiting"}})()  # type: ignore[assignment]

    async def scenario() -> bool:
        return await svc.refresh_token_if_due()

    assert asyncio.run(scenario()) is False
    assert fake.token_calls == 0
    svc.users.close()


def test_auth_start_error_returns_400_without_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "cs-secret-should-stay-hidden"
    fake = FakeTwitch(client_id="custom-cid")
    original = fake.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/device":
            return httpx.Response(400, json={"status": 400, "message": "invalid client"})
        return original(request)

    svc = _make_service(
        tmp_path,
        transport=httpx.MockTransport(handler),
        config=Config(auto_start=False, channel="testchan", twitch_client_id="custom-cid", twitch_client_secret=secret),
    )
    app = create_app(svc)
    with TestClient(app, headers={"X-TTS-Token": svc.api_token}) as client:
        response = client.post("/api/auth/start")
        assert response.status_code == 400
        detail = response.json()["detail"]
        assert "invalid client" in detail
        assert secret not in response.text
        status = client.get("/api/auth/status").json()
        assert status["flow"]["state"] == "idle"
    svc.users.close()


def _store_with_tokens(path: Path) -> TokenStore:
    store = TokenStore(path)
    store.save(
        {
            "access_token": "old-access",
            "refresh_token": "old-refresh",
            "expires_at": time.time() + 3600,
            "client_id": "cid",
            "scopes": REQUIRED_SCOPES,
        }
    )
    return store


def test_device_flow_requests_optional_channel_points_scope(tmp_path: Path) -> None:
    scopes = [*REQUIRED_SCOPES, "channel:read:redemptions", "channel:manage:redemptions"]
    fake = FakeTwitch(client_id="cid", scopes=scopes, token_responses=[_ok_token()])
    store = TokenStore(tmp_path / "tokens.json")
    flow = DeviceCodeFlow(
        store,
        "cid",
        "",
        transport=fake.transport(),
        groups=["channel_points"],
    )

    async def scenario() -> dict[str, Any]:
        await flow.start()
        return await _wait_finished(flow)

    final = asyncio.run(scenario())
    assert final["state"] == "done"
    assert fake.forms("/oauth2/device") == [
        {
            "client_id": "cid",
            "scopes": "user:read:chat chat:read channel:read:redemptions channel:manage:redemptions",
        }
    ]
    token_forms = fake.forms("/oauth2/token")
    assert token_forms and all(
        form["scopes"]
        == "user:read:chat chat:read channel:read:redemptions channel:manage:redemptions"
        for form in token_forms
    )
    info = store.info("cid")
    assert info["authorized"] is True
    assert info["scope_groups"]["channel_points"]["granted"] is True
    assert info["extra_scopes"] == []


def test_auth_api_can_request_channel_points_without_logout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scopes = [*REQUIRED_SCOPES, "channel:read:redemptions", "channel:manage:redemptions"]
    fake = FakeTwitch(
        client_id=DEFAULT_TWITCH_CLIENT_ID,
        scopes=scopes,
        token_responses=[_ok_token()],
        interval=0.01,
    )
    svc = _make_service(
        tmp_path,
        transport=fake.transport(),
        config=Config(
            auto_start=False,
            channel="testchan",
            channel_points={"enabled": True, "reward_id": "reward-1", "reward_title": "Награда"},
        ),
    )
    _save_authorized_token(svc, age_seconds=0)
    monkeypatch.setattr("tts_app.server.webbrowser.open", lambda _url: True)
    app = create_app(svc)
    with TestClient(app, headers={"X-TTS-Token": svc.api_token}) as client:
        before = client.get("/api/auth/status").json()
        assert before["tokens"]["authorized"] is True
        assert before["tokens"]["scope_groups"]["channel_points"]["granted"] is False

        started = client.post("/api/auth/start", json={"groups": ["channel_points"]})
        assert started.status_code == 200
        assert started.json()["flow"]["state"] == "waiting"

        deadline = time.time() + 3.0
        data: dict[str, Any] = {}
        while time.time() < deadline:
            data = client.get("/api/auth/status").json()
            if data["flow"]["state"] == "done":
                break
            time.sleep(0.01)
        assert data["flow"]["state"] == "done"
        assert data["tokens"]["authorized"] is True
        assert data["tokens"]["scope_groups"]["channel_points"]["granted"] is True
        assert fake.device_calls == 1
        forms = fake.forms("/oauth2/device")
        assert forms == [
            {
                "client_id": DEFAULT_TWITCH_CLIENT_ID,
                "scopes": "user:read:chat chat:read channel:read:redemptions channel:manage:redemptions",
            }
        ]
    svc.users.close()


@pytest.mark.parametrize("mode", ["500", "429", "timeout", "connect"])
def test_token_manager_refresh_keeps_rotated_tokens_on_transient_validate_error(
    tmp_path: Path, mode: str
) -> None:
    store = _store_with_tokens(tmp_path / "tokens.json")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "new-access",
                    "refresh_token": "new-refresh",
                    "expires_in": 3600,
                },
            )
        if request.url.path == "/oauth2/validate":
            if mode == "timeout":
                raise httpx.ReadTimeout("slow validate", request=request)
            if mode == "connect":
                raise httpx.ConnectError("network down", request=request)
            return httpx.Response(int(mode), json={"message": "temporary"})
        return httpx.Response(404)

    tm = TokenManager(store, "cid", "", transport=httpx.MockTransport(handler))
    with pytest.raises(NetworkError):
        asyncio.run(tm.force_refresh())
    saved = store.load()
    assert saved["access_token"] == "new-access"
    assert saved["refresh_token"] == "new-refresh"
    assert saved["client_id"] == "cid"


def test_token_manager_refresh_invalid_client_keeps_tokens(tmp_path: Path) -> None:
    store = _store_with_tokens(tmp_path / "tokens.json")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(400, json={"status": 400, "message": "invalid client"})
        return httpx.Response(404)

    tm = TokenManager(store, "cid", "", transport=httpx.MockTransport(handler))
    with pytest.raises(AuthError, match="Client ID или Client Secret"):
        asyncio.run(tm.force_refresh())
    saved = store.load()
    assert saved["access_token"] == "old-access"
    assert saved["refresh_token"] == "old-refresh"


def test_token_manager_refresh_unknown_4xx_keeps_tokens(tmp_path: Path) -> None:
    store = _store_with_tokens(tmp_path / "tokens.json")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(400, json={"status": 400, "message": "unexpected refusal"})
        return httpx.Response(404)

    tm = TokenManager(store, "cid", "", transport=httpx.MockTransport(handler))
    with pytest.raises(AuthError, match="обновление токена"):
        asyncio.run(tm.force_refresh())
    assert store.load()["refresh_token"] == "old-refresh"


def test_device_poll_once_retries_transient_errors(tmp_path: Path) -> None:
    fake = FakeTwitch(
        token_responses=[
            (429, {"message": "too many requests"}),
            (503, {"message": "service unavailable"}),
            (400, {"message": "authorization_pending"}),
        ]
    )
    flow = DeviceCodeFlow(TokenStore(tmp_path / "tokens.json"), "cid", transport=fake.transport())
    flow._device_code = "device-secret-code"

    async def scenario() -> None:
        with pytest.raises(NetworkError):
            await flow._poll_once()
        with pytest.raises(NetworkError):
            await flow._poll_once()
        assert await flow._poll_once() == ("pending", None)

    asyncio.run(scenario())


@pytest.mark.parametrize("status", [429, 500, 503])
def test_device_flow_validate_token_transient_status(tmp_path: Path, status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/validate":
            return httpx.Response(status, json={"message": "temporary"})
        return httpx.Response(404)

    flow = DeviceCodeFlow(
        TokenStore(tmp_path / "tokens.json"), "cid", transport=httpx.MockTransport(handler)
    )
    with pytest.raises(NetworkError):
        asyncio.run(flow._validate_token("access-token"))


def test_device_flow_validate_token_network_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("network down", request=request)

    flow = DeviceCodeFlow(
        TokenStore(tmp_path / "tokens.json"), "cid", transport=httpx.MockTransport(handler)
    )
    with pytest.raises(NetworkError):
        asyncio.run(flow._validate_token("access-token"))
