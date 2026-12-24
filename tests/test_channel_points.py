from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from helpers import create_stub_models

from tts_app.config import Config, ConfigStore
from tts_app.events import EventBus
from tts_app.server import create_app
from tts_app.service import TTSService
from tts_app.twitch.auth import REQUIRED_SCOPES
from tts_app.twitch.eventsub import HelixError, TwitchApi, build_custom_reward_payload

FULL_CP_SCOPES = [
    *REQUIRED_SCOPES,
    "channel:read:redemptions",
    "channel:manage:redemptions",
]
READ_CP_SCOPES = [*REQUIRED_SCOPES, "channel:read:redemptions"]


def _redemption(
    redemption_id: str = "red-1",
    user_input: str = "привет",
    *,
    reward_id: str = "reward-1",
    status: str = "unfulfilled",
    nick: str = "viewer",
) -> dict[str, Any]:
    return {
        "id": redemption_id,
        "status": status,
        "user_login": nick,
        "user_name": nick.capitalize(),
        "user_input": user_input,
        "reward": {"id": reward_id, "title": "Озвучка сообщения", "cost": 500},
    }


def _make_service(tmp_path: Path, **config_overrides: Any) -> TTSService:
    values: dict[str, Any] = {
        "auto_start": False,
        "channel": "testchan",
        "channel_points": {
            "enabled": True,
            "reward_id": "reward-1",
            "reward_title": "Озвучка сообщения",
        },
    }
    values.update(config_overrides)
    store = ConfigStore(tmp_path / "config.json")
    store.save(Config(**values))
    return TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        models_dir=create_stub_models(tmp_path / "models"),
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
    )


def _save_token(svc: TTSService, scopes: list[str] | None = None) -> None:
    client_id = svc.store.get().twitch_client_id
    svc.token_store.save(
        {
            "access_token": "access",
            "refresh_token": "refresh",
            "expires_at": time.time() + 3600,
            "user_id": "4242",
            "login": "tester",
            "scopes": list(scopes or FULL_CP_SCOPES),
            "client_id": client_id,
        }
    )


class _FakeManager:
    force_refresh_calls = 0

    def __init__(self, store=None, *args, **kwargs) -> None:
        self.store = store

    async def ensure_valid(self) -> dict[str, Any]:
        data = self.store.load() if self.store is not None and hasattr(self.store, "load") else {}
        return {
            "access_token": "access",
            "user_id": str(data.get("user_id") or "4242"),
            "login": str(data.get("login") or "tester"),
        }

    async def force_refresh(self) -> dict[str, Any]:
        type(self).force_refresh_calls += 1
        return await self.ensure_valid()


class _FakeRewardsApi:
    def __init__(self, client_id: str = "", *args, **kwargs) -> None:
        self.client_id = client_id
        self.general: list[dict[str, Any]] = []
        self.manageable: list[dict[str, Any]] = []
        self.list_calls: list[bool] = []
        self.create_calls: list[tuple[str, dict[str, Any]]] = []
        self.delete_calls: list[tuple[str, str]] = []
        self.update_calls: list[tuple[str, str, str, str]] = []
        self.list_error: Exception | None = None
        self.manageable_error: Exception | None = None
        self.create_error: Exception | None = None
        self.delete_error: Exception | None = None
        self.update_error: Exception | None = None
        self.created_reward: dict[str, Any] | None = None

    async def get_user_by_login(self, login: str, access_token: str) -> dict[str, Any]:
        return {"id": "4242", "login": login}

    async def list_custom_rewards(
        self,
        broadcaster_id: str,
        access_token: str,
        *,
        only_manageable_rewards: bool = False,
    ) -> list[dict[str, Any]]:
        self.list_calls.append(only_manageable_rewards)
        if only_manageable_rewards and self.manageable_error is not None:
            raise self.manageable_error
        if self.list_error is not None:
            raise self.list_error
        source = self.manageable if only_manageable_rewards else self.general
        return [dict(item) for item in source]

    async def create_custom_reward(
        self,
        broadcaster_id: str,
        access_token: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        self.create_calls.append((broadcaster_id, dict(payload)))
        if self.create_error is not None:
            raise self.create_error
        if self.created_reward is not None:
            created = dict(self.created_reward)
        else:
            created = {
                "id": "reward-created",
                "title": payload.get("title", ""),
                "cost": payload.get("cost", 0),
                "prompt": payload.get("prompt", ""),
                "is_enabled": True,
                "is_paused": False,
                "is_user_input_required": True,
                "should_redemptions_skip_request_queue": False,
            }
        self.general.append(created)
        self.manageable.append(created)
        return dict(created)

    async def delete_custom_reward(
        self,
        broadcaster_id: str,
        reward_id: str,
        access_token: str,
    ) -> None:
        self.delete_calls.append((broadcaster_id, reward_id))
        if self.delete_error is not None:
            raise self.delete_error
        self.general = [item for item in self.general if item.get("id") != reward_id]
        self.manageable = [item for item in self.manageable if item.get("id") != reward_id]

    async def update_redemption_status(
        self,
        broadcaster_id: str,
        reward_id: str,
        redemption_id: str,
        status: str,
        access_token: str,
    ) -> dict[str, Any]:
        self.update_calls.append((broadcaster_id, reward_id, redemption_id, status))
        if self.update_error is not None:
            raise self.update_error
        return {}


def _install_fake_api(monkeypatch: pytest.MonkeyPatch, api: _FakeRewardsApi) -> None:
    monkeypatch.setattr("tts_app.twitch_runner.TokenManager", _FakeManager)
    monkeypatch.setattr("tts_app.twitch_runner.TwitchApi", lambda _client_id: api)


def _reward_item(
    reward_id: str,
    title: str,
    *,
    cost: int = 500,
    user_input: bool = True,
    skip_queue: bool = False,
    enabled: bool = True,
    paused: bool = False,
) -> dict[str, Any]:
    return {
        "id": reward_id,
        "title": title,
        "cost": cost,
        "prompt": "Введите текст",
        "is_user_input_required": user_input,
        "is_enabled": enabled,
        "is_paused": paused,
        "should_redemptions_skip_request_queue": skip_queue,
    }


def test_channel_points_require_broadcaster_account_without_token_refresh(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = _make_service(tmp_path)
    try:
        _save_token(svc, FULL_CP_SCOPES)
        # Токен принадлежит другому аккаунту (например, бот-аккаунту), а канал чужой.
        svc.token_store.save(
            {
                "access_token": "access",
                "refresh_token": "refresh",
                "expires_at": time.time() + 3600,
                "user_id": "999",
                "login": "bot_account",
                "scopes": list(FULL_CP_SCOPES),
                "client_id": svc.store.get().twitch_client_id,
            }
        )
        api = _FakeRewardsApi()
        api.general = [_reward_item("reward-1", "Награда")]
        api.manageable = [_reward_item("reward-1", "Награда")]
        _install_fake_api(monkeypatch, api)
        _FakeManager.force_refresh_calls = 0

        with pytest.raises(ValueError) as exc:
            asyncio.run(svc.channel_point_rewards())
        message = str(exc.value)
        assert "только под аккаунтом канала" in message
        assert "bot_account" in message
        assert "testchan" in message
        assert "не сбрасывается" in message
        # Важно: ложного 401 и лишнего refresh/списка наград быть не должно.
        assert api.list_calls == []
        assert _FakeManager.force_refresh_calls == 0

        with pytest.raises(ValueError, match="только под аккаунтом канала"):
            asyncio.run(svc.create_channel_point_reward({"title": "Тест", "cost": 100}))
        assert api.create_calls == []
        _FakeManager.force_refresh_calls = 0

        # Ошибка Helix с тем же текстом тоже не должна приводить к refresh.
        svc.store.update({"channel_points": {"reward_id": "reward-1"}})
        svc._twitch._manageable_reward_ids = {"reward-1"}
        api.update_error = HelixError(
            401,
            "The ID in broadcaster_id must match the user ID found in the request's OAuth token.",
        )
        # update_redemption_status ловит ошибку и возвращает False, refresh не делает.
        assert (
            asyncio.run(svc._twitch.update_redemption_status("red-1", "reward-1", "FULFILLED"))
            is False
        )
        assert _FakeManager.force_refresh_calls == 0
    finally:
        svc.users.close()


def test_config_channel_points_defaults_and_validation() -> None:
    defaults = Config()
    assert defaults.channel_points.enabled is False
    assert defaults.channel_points.reward_id == ""
    assert defaults.channel_points.reward_title == ""
    assert defaults.channel_points.skip_repeated_token is True
    assert defaults.channel_points.skip_consecutive_repeats is True

    loaded = Config.model_validate(
        {
            "version": 2,
            "channel_points": {
                "enabled": True,
                "reward_id": "  reward-42  ",
                "reward_title": "  Озвучка  ",
            },
        }
    )
    assert loaded.channel_points.enabled is True
    assert loaded.channel_points.reward_id == "reward-42"
    assert loaded.channel_points.reward_title == "Озвучка"


def test_custom_reward_payload_validation_and_flags() -> None:
    payload = build_custom_reward_payload(
        title="  Озвучка сообщения  ",
        cost=500,
        prompt="  Введите текст  ",
        background_color="#123abc",
        global_cooldown_seconds=30,
    )
    assert payload == {
        "title": "Озвучка сообщения",
        "cost": 500,
        "prompt": "Введите текст",
        "background_color": "#123abc",
        "is_enabled": True,
        "is_user_input_required": True,
        "should_redemptions_skip_request_queue": False,
        "is_global_cooldown_enabled": True,
        "global_cooldown_seconds": 30,
    }
    without_cooldown = build_custom_reward_payload(title="Тест", cost=1, global_cooldown_seconds=0)
    assert without_cooldown["is_user_input_required"] is True
    assert without_cooldown["should_redemptions_skip_request_queue"] is False
    assert without_cooldown["is_global_cooldown_enabled"] is False
    assert "global_cooldown_seconds" not in without_cooldown
    assert without_cooldown["background_color"] == "#9146ff"

    for kwargs in (
        {"title": "   ", "cost": 100},
        {"title": "x" * 46, "cost": 100},
        {"title": "Тест", "cost": 0},
        {"title": "Тест", "cost": True},
        {"title": "Тест", "cost": 1_000_000_001},
        {"title": "Тест", "cost": 100, "prompt": "x" * 201},
        {"title": "Тест", "cost": 100, "background_color": "red"},
        {"title": "Тест", "cost": 100, "global_cooldown_seconds": -1},
        {"title": "Тест", "cost": 100, "global_cooldown_seconds": 86_401},
    ):
        with pytest.raises(ValueError):
            build_custom_reward_payload(**kwargs)


def test_twitch_api_custom_reward_http_methods() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        calls.append(
            {
                "method": request.method,
                "path": request.url.path,
                "params": dict(request.url.params),
                "json": body,
            }
        )
        if request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "reward-created",
                            "title": "Тест",
                            "cost": 500,
                            "is_user_input_required": True,
                            "should_redemptions_skip_request_queue": False,
                        }
                    ]
                },
            )
        if request.method == "DELETE":
            return httpx.Response(204)
        if request.method == "PATCH":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={"data": []})

    api = TwitchApi("cid", transport=httpx.MockTransport(handler))
    payload = build_custom_reward_payload(title="Тест", cost=500, prompt="Текст")

    async def scenario() -> None:
        await api.list_custom_rewards("4242", "tok")
        await api.list_custom_rewards("4242", "tok", only_manageable_rewards=True)
        await api.create_custom_reward("4242", "tok", payload)
        await api.delete_custom_reward("4242", "reward-1", "tok")
        await api.update_redemption_status("4242", "reward-1", "red-1", "FULFILLED", "tok")

    asyncio.run(scenario())
    assert calls[0] == {
        "method": "GET",
        "path": "/helix/channel_points/custom_rewards",
        "params": {"broadcaster_id": "4242"},
        "json": None,
    }
    assert calls[1]["params"] == {"broadcaster_id": "4242", "only_manageable_rewards": "true"}
    assert calls[2]["method"] == "POST"
    assert calls[2]["path"] == "/helix/channel_points/custom_rewards"
    assert calls[2]["params"] == {"broadcaster_id": "4242"}
    assert calls[2]["json"]["is_user_input_required"] is True
    assert calls[2]["json"]["should_redemptions_skip_request_queue"] is False
    assert calls[3]["method"] == "DELETE"
    assert calls[3]["params"] == {"broadcaster_id": "4242", "id": "reward-1"}
    assert calls[4]["method"] == "PATCH"
    assert calls[4]["path"] == "/helix/channel_points/custom_rewards/redemptions"
    assert calls[4]["params"] == {
        "broadcaster_id": "4242",
        "reward_id": "reward-1",
        "id": "red-1",
    }
    assert calls[4]["json"] == {"status": "FULFILLED"}


def test_redemption_bypasses_command_roles_cooldown_and_fast_chat(tmp_path: Path) -> None:
    svc = _make_service(
        tmp_path,
        fast_chat={
            "enabled": True,
            "threshold": 1,
            "window_sec": 10,
            "pause_sec": 3,
            "max_queue": 5,
            "max_backlog_sec": 3,
        },
    )
    try:
        # Роль all выключена, команда не используется, кулдаун 15с и fast-chat включены.
        svc._twitch._on_twitch_redemption_event(_redemption("red-1", "первый"))
        assert svc.gen_queue.qsize() == 1
        job = svc.gen_queue.get_nowait()
        assert job.id == "redemption-red-1"
        assert job.nick == "viewer"
        assert job.text == "первый"

        svc._twitch._on_twitch_redemption_event(_redemption("red-2", "второй"))
        assert svc.gen_queue.qsize() == 1
        job2 = svc.gen_queue.get_nowait()
        assert job2.id == "redemption-red-2"
        assert job2.text == "второй"
        entries = {item["id"]: item for item in svc.jobs_snapshot()}
        assert entries["redemption-red-1"]["source"] == "channel_points"
        assert entries["redemption-red-2"]["source"] == "channel_points"

        # Повтор того же redemption.id, чужая награда, не-unfulfilled и пустой текст игнорируются.
        svc._twitch._on_twitch_redemption_event(_redemption("red-2", "второй"))
        svc._twitch._on_twitch_redemption_event(_redemption("red-3", "чужая", reward_id="other"))
        svc._twitch._on_twitch_redemption_event(_redemption("red-4", "позже", status="fulfilled"))
        svc._twitch._on_twitch_redemption_event(_redemption("red-5", "   "))
        assert svc.gen_queue.qsize() == 0

        # При выключенной награде редимпы не обрабатываются.
        svc.store.update({"channel_points": {"enabled": False}})
        svc._twitch._on_twitch_redemption_event(_redemption("red-6", "выключено"))
        assert svc.gen_queue.qsize() == 0
    finally:
        svc.users.close()


def test_chat_echo_of_selected_reward_is_not_processed_twice(tmp_path: Path) -> None:
    svc = _make_service(
        tmp_path,
        all_messages={"enabled": True},
        allow_roles={"all": True},
        fast_chat={"enabled": False},
        chat_filters={
            "skip_consecutive_repeats": True,
            "repeat_message_limit": 2,
            "repeat_window_sec": 30,
        },
    )
    calls: list[tuple[str, str, str]] = []
    svc._twitch.schedule_redemption_status = lambda rid, rew, st: calls.append((rid, rew, st))  # type: ignore[method-assign]
    try:
        # Twitch дублирует ввод награды как chat message с custom reward id.
        svc.handle_chat_event(
            {
                "message_id": "chat-echo-1",
                "chatter_user_login": "viewer",
                "chatter_user_name": "Viewer",
                "message": {"text": "уникальный текст", "fragments": []},
                "badges": [],
                "channel_points_custom_reward_id": "reward-1",
            }
        )
        assert svc.gen_queue.qsize() == 0
        assert svc.jobs_snapshot() == []

        # Сам редимп с тем же уникальным текстом проходит один раз и не считается повтором.
        svc.handle_channel_points_redemption(_redemption("red-unique", "уникальный текст"))
        assert svc.gen_queue.qsize() == 1
        job = svc.gen_queue.get_nowait()
        assert job.id == "redemption-red-unique"
        entries = svc.jobs_snapshot()
        assert [item["id"] for item in entries] == ["redemption-red-unique"]
        assert entries[0]["skip_reason"] is None
        assert calls == []

        # Чат с другим reward id (не выбранная награда) обрабатывается как обычное сообщение.
        svc.handle_chat_event(
            {
                "message_id": "chat-other-reward",
                "chatter_user_login": "viewer2",
                "chatter_user_name": "Viewer2",
                "message": {"text": "другое сообщение", "fragments": []},
                "badges": [],
                "channel_points_custom_reward_id": "other-reward",
            }
        )
        assert svc.gen_queue.qsize() == 1
    finally:
        svc.users.close()


def test_reward_repeat_filters_follow_reward_toggles(tmp_path: Path) -> None:
    def make_service(folder: str, *, skip_token: bool, skip_messages: bool) -> TTSService:
        base = tmp_path / folder
        base.mkdir(parents=True, exist_ok=True)
        return _make_service(
            base,
            channel_points={
                "enabled": True,
                "reward_id": "reward-1",
                "reward_title": "Озвучка сообщения",
                "skip_repeated_token": skip_token,
                "skip_consecutive_repeats": skip_messages,
            },
            chat_filters={
                "skip_consecutive_repeats": True,
                "repeat_message_limit": 2,
                "repeat_window_sec": 30,
            },
            allow_roles={"all": True},
            fast_chat={"enabled": False},
        )

    svc_on = make_service("on", skip_token=True, skip_messages=True)
    calls_on: list[tuple[str, str, str]] = []
    svc_on._twitch.schedule_redemption_status = lambda rid, rew, st: calls_on.append((rid, rew, st))  # type: ignore[method-assign]
    try:
        svc_on.handle_channel_points_redemption(_redemption("red-1", "уникальный"))
        svc_on.handle_channel_points_redemption(_redemption("red-2", "уникальный"))
        svc_on.handle_channel_points_redemption(_redemption("red-3", "слово слово слово"))
        assert svc_on.gen_queue.qsize() == 1
        assert calls_on == [
            ("red-2", "reward-1", "CANCELED"),
            ("red-3", "reward-1", "CANCELED"),
        ]
        skipped = {item["id"]: item["skip_reason"] for item in svc_on.jobs_snapshot()}
        assert "Повтор сообщения подряд" in skipped["redemption-red-2"]
        assert "Повтор слова" in skipped["redemption-red-3"]
    finally:
        svc_on.users.close()

    svc_off = make_service("off", skip_token=False, skip_messages=False)
    calls_off: list[tuple[str, str, str]] = []
    svc_off._twitch.schedule_redemption_status = lambda rid, rew, st: calls_off.append((rid, rew, st))  # type: ignore[method-assign]
    try:
        svc_off.handle_channel_points_redemption(_redemption("red-4", "слово слово слово"))
        svc_off.handle_channel_points_redemption(_redemption("red-5", "повтор"))
        svc_off.handle_channel_points_redemption(_redemption("red-6", "повтор"))
        assert svc_off.gen_queue.qsize() == 3
        assert calls_off == []
        job = svc_off.gen_queue.get_nowait()
        svc_off._update_job(job.id, status="done")
        assert calls_off == [(job.id.removeprefix("redemption-"), "reward-1", "FULFILLED")]

        # Награда с выключенными тумблерами не засоряет состояние повторов чата.
        svc_off.handle_chat_event(
            {
                "message_id": "chat-1",
                "chatter_user_login": "viewer",
                "chatter_user_name": "Viewer",
                "message": {"text": "!tts повтор", "fragments": []},
                "badges": [],
            }
        )
        assert svc_off.gen_queue.qsize() == 3  # 2 оставшиеся награды + чат
    finally:
        svc_off.users.close()


def test_repeat_filter_toggle_does_not_reconnect_event_sub(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = _make_service(tmp_path)
    try:
        stops: list[bool] = []
        starts: list[bool] = []

        async def fake_stop() -> None:
            stops.append(True)

        async def fake_start() -> None:
            starts.append(True)

        monkeypatch.setattr(svc, "_bot_running", lambda: True)
        monkeypatch.setattr(svc, "stop_bot", fake_stop)
        monkeypatch.setattr(svc, "start_bot", fake_start)

        asyncio.run(
            svc.apply_config(
                {
                    "channel_points": {
                        "skip_repeated_token": False,
                        "skip_consecutive_repeats": False,
                    }
                }
            )
        )
        assert stops == [] and starts == []
        assert svc.store.get().channel_points.skip_repeated_token is False
        assert svc.store.get().channel_points.skip_consecutive_repeats is False

        asyncio.run(
            svc.apply_config(
                {"channel_points": {"reward_id": "reward-2", "reward_title": "Другая"}}
            )
        )
        assert stops == [True]
        assert starts == [True]
    finally:
        svc.users.close()


def test_redemption_keeps_filters_max_chars_and_user_voice(tmp_path: Path) -> None:
    svc = _make_service(
        tmp_path,
        max_chars={"all": 10, "whitelist": 120},
        chat_filters={"stop_words": ["плохо"]},
        fast_chat={"enabled": False},
    )
    try:
        svc.handle_channel_points_redemption(_redemption("red-10", "плохо abcdefghijkl"))
        job = svc.gen_queue.get_nowait()
        assert job.text == "abcdefghij"
        assert job.voice == "f1"

        # Личный голос и префикс ника из локальной таблицы пользователей сохраняются.
        svc.users.set_user(
            "viewer", level="whitelist", voice="irina", speak_nick=True, no_command=False
        )
        svc.handle_channel_points_redemption(_redemption("red-11", "привет"))
        job2 = svc.gen_queue.get_nowait()
        assert job2.voice == "irina"
        assert job2.text == "viewer пишет: привет"

        # Заблокированный пользователь не озвучивается, причина остаётся в истории.
        svc.users.set_user("viewer", level="whitelist", blocked=True)
        svc.handle_channel_points_redemption(_redemption("red-12", "нельзя"))
        assert svc.gen_queue.qsize() == 0
        skipped = next(item for item in svc.jobs_snapshot() if item["id"] == "redemption-red-12")
        assert skipped["status"] == "skipped"
        assert "Награда:" in skipped["skip_reason"]
        assert "запрещена" in skipped["skip_reason"]
    finally:
        svc.users.close()


def test_list_custom_rewards_merges_manageable_and_marks_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = _make_service(tmp_path)
    try:
        _save_token(svc, READ_CP_SCOPES)
        api = _FakeRewardsApi()
        api.general = [
            _reward_item("reward-1", "Озвучка сообщения"),
            _reward_item("reward-2", "Ручная", user_input=False, skip_queue=True),
        ]
        api.manageable = [_reward_item("reward-1", "Озвучка сообщения")]
        _install_fake_api(monkeypatch, api)

        rewards = asyncio.run(svc.channel_point_rewards())
        assert api.list_calls == [False, True]
        assert rewards == [
            {
                "id": "reward-1",
                "title": "Озвучка сообщения",
                "cost": 500,
                "prompt": "Введите текст",
                "is_user_input_required": True,
                "is_enabled": True,
                "is_paused": False,
                "should_redemptions_skip_request_queue": False,
                "is_manageable": True,
            },
            {
                "id": "reward-2",
                "title": "Ручная",
                "cost": 500,
                "prompt": "Введите текст",
                "is_user_input_required": False,
                "is_enabled": True,
                "is_paused": False,
                "should_redemptions_skip_request_queue": True,
                "is_manageable": False,
            },
        ]

        api.list_error = HelixError(403, "forbidden")
        with pytest.raises(HelixError) as exc:
            asyncio.run(svc.channel_point_rewards())
        assert exc.value.status_code == 403

        # Read-only токен: если only_manageable_rewards вернул 403, список всё равно читается.
        api.list_error = None
        api.manageable_error = HelixError(403, "missing manage scope")
        read_only_rewards = asyncio.run(svc.channel_point_rewards())
        assert {item["id"]: item["is_manageable"] for item in read_only_rewards} == {
            "reward-1": False,
            "reward-2": False,
        }

        # Старый токен без read/manage не получает доступ к наградам.
        svc.token_store.save(
            {
                "access_token": "access",
                "refresh_token": "refresh",
                "expires_at": time.time() + 3600,
                "user_id": "42",
                "login": "tester",
                "scopes": list(REQUIRED_SCOPES),
                "client_id": svc.store.get().twitch_client_id,
            }
        )
        with pytest.raises(ValueError, match="Нет доступа"):
            asyncio.run(svc.channel_point_rewards())
    finally:
        svc.users.close()


def test_create_custom_reward_selects_reward_and_requires_manage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = _make_service(tmp_path)
    try:
        _save_token(svc, READ_CP_SCOPES)
        api = _FakeRewardsApi()
        _install_fake_api(monkeypatch, api)
        with pytest.raises(ValueError, match="channel:manage:redemptions"):
            asyncio.run(
                svc.create_channel_point_reward(
                    {"title": "Без права", "cost": 100}
                )
            )
        assert api.create_calls == []

        _save_token(svc, FULL_CP_SCOPES)
        api.general = [_reward_item("reward-1", "Старая")]
        api.manageable = [_reward_item("reward-1", "Старая")]
        api.created_reward = {
            "id": "reward-new",
            "title": "Новая озвучка",
            "cost": 700,
            "prompt": "Введите текст",
            "is_enabled": True,
            "is_paused": False,
            "is_user_input_required": True,
            "should_redemptions_skip_request_queue": False,
        }
        result = asyncio.run(
            svc.create_channel_point_reward(
                {
                    "title": "  Новая озвучка  ",
                    "cost": 700,
                    "prompt": "Введите текст",
                    "background_color": "#112233",
                    "global_cooldown_seconds": 15,
                }
            )
        )
        assert len(api.create_calls) == 1
        broadcaster_id, sent = api.create_calls[0]
        assert broadcaster_id == "4242"
        assert sent["title"] == "Новая озвучка"
        assert sent["cost"] == 700
        assert sent["prompt"] == "Введите текст"
        assert sent["background_color"] == "#112233"
        assert sent["is_user_input_required"] is True
        assert sent["should_redemptions_skip_request_queue"] is False
        assert sent["is_global_cooldown_enabled"] is True
        assert sent["global_cooldown_seconds"] == 15
        cfg = svc.store.get()
        assert cfg.channel_points.reward_id == "reward-new"
        assert cfg.channel_points.reward_title == "Новая озвучка"
        assert result["reward"]["id"] == "reward-new"
        assert result["reward"]["is_manageable"] is True
        assert {item["id"]: item["is_manageable"] for item in result["rewards"]} == {
            "reward-1": True,
            "reward-new": True,
        }
    finally:
        svc.users.close()


def test_delete_foreign_reward_rejected_and_selected_reward_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = _make_service(tmp_path)
    try:
        _save_token(svc, FULL_CP_SCOPES)
        api = _FakeRewardsApi()
        api.general = [
            _reward_item("reward-1", "Моя награда"),
            _reward_item("reward-manual", "Ручная"),
        ]
        api.manageable = [_reward_item("reward-1", "Моя награда")]
        _install_fake_api(monkeypatch, api)

        with pytest.raises(ValueError, match="вручную"):
            asyncio.run(svc.delete_channel_point_reward("reward-manual"))
        assert api.delete_calls == []

        starts: list[bool] = []
        stops: list[bool] = []

        async def fake_stop() -> None:
            stops.append(True)

        async def fake_start() -> None:
            starts.append(True)

        monkeypatch.setattr(svc, "_bot_running", lambda: True)
        monkeypatch.setattr(svc, "stop_bot", fake_stop)
        monkeypatch.setattr(svc, "start_bot", fake_start)

        result = asyncio.run(svc.delete_channel_point_reward("reward-1"))
        assert api.delete_calls == [("4242", "reward-1")]
        assert result["ok"] is True
        assert result["selected_reset"] is True
        assert stops == [True]
        assert starts == [True]
        cfg = svc.store.get()
        assert cfg.channel_points.enabled is False
        assert cfg.channel_points.reward_id == ""
        assert cfg.channel_points.reward_title == ""
        assert [item["id"] for item in result["rewards"]] == ["reward-manual"]
    finally:
        svc.users.close()


def test_channel_points_rewards_api_errors_and_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = _make_service(tmp_path)
    app = create_app(svc)
    try:
        with TestClient(app, headers={"X-TTS-Token": svc.api_token}) as client:
            async def ok_rewards() -> list[dict[str, Any]]:
                return [
                    {
                        "id": "reward-1",
                        "title": "Озвучка",
                        "cost": 500,
                        "prompt": "Введите текст",
                        "is_user_input_required": True,
                        "is_enabled": True,
                        "is_paused": False,
                        "should_redemptions_skip_request_queue": False,
                        "is_manageable": True,
                    }
                ]

            monkeypatch.setattr(svc, "channel_point_rewards", ok_rewards)
            response = client.get("/api/channel_points/rewards")
            assert response.status_code == 200
            reward = response.json()["rewards"][0]
            assert reward["is_user_input_required"] is True
            assert reward["is_manageable"] is True

            async def forbidden_rewards() -> list[dict[str, Any]]:
                raise HelixError(403, "forbidden")

            monkeypatch.setattr(svc, "channel_point_rewards", forbidden_rewards)
            forbidden = client.get("/api/channel_points/rewards")
            assert forbidden.status_code == 403
            assert "компаньонам и партнёрам Twitch" in forbidden.json()["detail"]

            async def mismatch_rewards() -> list[dict[str, Any]]:
                raise HelixError(
                    401,
                    "Helix custom_rewards 401: The ID in broadcaster_id must match the user ID found in the request's OAuth token.",
                )

            monkeypatch.setattr(svc, "channel_point_rewards", mismatch_rewards)
            mismatch = client.get("/api/channel_points/rewards")
            assert mismatch.status_code == 400
            mismatch_detail = mismatch.json()["detail"]
            assert "аккаунтом канала" in mismatch_detail
            assert "недействителен" not in mismatch_detail

            seen_groups: list[list[str] | None] = []

            async def no_auth(groups: list[str] | None = None) -> dict[str, Any]:
                seen_groups.append(groups)
                return {
                    "state": "waiting",
                    "message": "подтвердите",
                    "user_code": "ABCD-EFGH",
                    "verification_uri": "javascript:alert(1)",
                    "login": "",
                    "mode": "public",
                }

            monkeypatch.setattr(svc, "start_auth", no_auth)
            started = client.post("/api/auth/start", json={"groups": ["channel_points"]})
            assert started.status_code == 200
            assert started.json()["flow"]["state"] == "waiting"
            assert seen_groups == [["channel_points"]]

            # POST: валидация полей и успешная передача дефолтов.
            created_payloads: list[dict[str, Any]] = []

            async def fake_create(payload: dict[str, Any]) -> dict[str, Any]:
                created_payloads.append(payload)
                return {
                    "reward": {
                        "id": "reward-new",
                        "title": "Тест",
                        "cost": 100,
                        "prompt": "",
                        "is_user_input_required": True,
                        "is_enabled": True,
                        "is_paused": False,
                        "should_redemptions_skip_request_queue": False,
                        "is_manageable": True,
                    },
                    "rewards": [],
                }

            monkeypatch.setattr(svc, "create_channel_point_reward", fake_create)
            created = client.post("/api/channel_points/rewards", json={"title": "Тест", "cost": 100})
            assert created.status_code == 200
            assert created_payloads[0] == {
                "title": "Тест",
                "cost": 100,
                "prompt": "",
                "background_color": "#9146ff",
                "global_cooldown_seconds": 0,
            }

            invalid_title = client.post("/api/channel_points/rewards", json={"title": " ", "cost": 100})
            assert invalid_title.status_code == 422
            invalid_cost = client.post(
                "/api/channel_points/rewards", json={"title": "Тест", "cost": 0}
            )
            assert invalid_cost.status_code == 422
            invalid_color = client.post(
                "/api/channel_points/rewards",
                json={"title": "Тест", "cost": 100, "background_color": "red"},
            )
            assert invalid_color.status_code == 422

            cases = [
                (
                    HelixError(400, 'Helix custom_rewards create 400: {"message":"A custom reward with the same title already exists."}'),
                    400,
                    "таким названием",
                ),
                (
                    HelixError(400, "maximum number of custom rewards reached"),
                    400,
                    "лимит 50",
                ),
                (
                    HelixError(403, "Missing scope: channel:manage:redemptions"),
                    403,
                    "channel:manage:redemptions",
                ),
                (
                    HelixError(403, "broadcaster is not a partner or affiliate"),
                    403,
                    "компаньонам и партнёрам Twitch",
                ),
                (
                    HelixError(
                        401,
                        "Helix custom_rewards 401: The ID in broadcaster_id must match the user ID found in the request's OAuth token.",
                    ),
                    400,
                    "аккаунтом канала",
                ),
            ]
            for error, expected_status, expected_text in cases:
                async def fail_create(_payload: dict[str, Any], _error=error) -> dict[str, Any]:
                    raise _error

                monkeypatch.setattr(svc, "create_channel_point_reward", fail_create)
                failed = client.post(
                    "/api/channel_points/rewards", json={"title": "Тест", "cost": 100}
                )
                assert failed.status_code == expected_status
                assert expected_text in failed.json()["detail"]

            # DELETE: успех, запрет чужой награды и ошибки.
            async def fake_delete(reward_id: str) -> dict[str, Any]:
                if reward_id == "reward-manual":
                    raise ValueError(
                        "Эту награду создали вручную в Twitch — удалить её из приложения нельзя."
                    )
                return {"ok": True, "rewards": [], "selected_reset": True}

            monkeypatch.setattr(svc, "delete_channel_point_reward", fake_delete)
            deleted = client.delete("/api/channel_points/rewards/reward-1")
            assert deleted.status_code == 200
            assert deleted.json()["selected_reset"] is True
            foreign = client.delete("/api/channel_points/rewards/reward-manual")
            assert foreign.status_code == 400
            assert "вручную" in foreign.json()["detail"]
    finally:
        svc.users.close()


def test_redemption_cancel_on_empty_filter_blocked_and_queue_full(tmp_path: Path) -> None:
    svc = _make_service(
        tmp_path,
        max_queue=1,
        chat_filters={"stop_words": ["плохо"]},
        fast_chat={"enabled": False},
    )
    calls: list[tuple[str, str, str]] = []
    svc._twitch.schedule_redemption_status = lambda rid, rew, st: calls.append((rid, rew, st))  # type: ignore[method-assign]
    try:
        # Пустой текст и фильтр стоп-слов.
        svc.handle_channel_points_redemption(_redemption("red-empty", "   "))
        svc.handle_channel_points_redemption(_redemption("red-filter", "плохо"))
        assert calls == [
            ("red-empty", "reward-1", "CANCELED"),
            ("red-filter", "reward-1", "CANCELED"),
        ]

        # Блокировка пользователя.
        svc.users.set_user("viewer", blocked=True)
        svc.handle_channel_points_redemption(_redemption("red-blocked", "привет"))
        assert calls[-1] == ("red-blocked", "reward-1", "CANCELED")
        svc.users.set_user("viewer", blocked=False)

        # Первый редимп занимает очередь, второй не влезает -> CANCELED.
        calls.clear()
        svc.handle_channel_points_redemption(_redemption("red-1", "первый"))
        assert svc.gen_queue.qsize() == 1
        assert calls == []
        svc.handle_channel_points_redemption(_redemption("red-2", "второй"))
        assert calls == [("red-2", "reward-1", "CANCELED")]
        skipped = next(item for item in svc.jobs_snapshot() if item["id"] == "redemption-red-2")
        assert skipped["status"] == "skipped"
        assert skipped["source"] == "channel_points"
    finally:
        svc.users.close()


def test_redemption_fulfilled_only_after_done_and_cancel_on_error(tmp_path: Path) -> None:
    svc = _make_service(tmp_path, fast_chat={"enabled": False})
    calls: list[tuple[str, str, str]] = []
    svc._twitch.schedule_redemption_status = lambda rid, rew, st: calls.append((rid, rew, st))  # type: ignore[method-assign]
    try:
        svc.handle_channel_points_redemption(_redemption("red-1", "привет"))
        job_id = svc.gen_queue.get_nowait().id
        assert calls == []

        # Синтез/готовность/воспроизведение ещё не фиксируют FULFILLED.
        svc._update_job(job_id, status="synthesizing")
        svc._update_job(job_id, status="ready")
        svc._update_job(job_id, status="playing")
        assert calls == []

        # Overlay сообщил, что фраза реально проиграна -> FULFILLED.
        svc.overlay_played(job_id)
        assert calls == [("red-1", "reward-1", "FULFILLED")]

        # Ошибка синтеза (в том числе после fallback) -> CANCELED.
        calls.clear()
        svc.handle_channel_points_redemption(_redemption("red-2", "второй"))
        error_job_id = svc.gen_queue.get_nowait().id
        svc._update_job(error_job_id, status="error", error="voice failed")
        assert calls == [("red-2", "reward-1", "CANCELED")]

        # Пропуск активной заявки -> CANCELED, статус не дублируется.
        calls.clear()
        svc.handle_channel_points_redemption(_redemption("red-3", "третий"))
        svc.skip(announce=False)
        assert calls == [("red-3", "reward-1", "CANCELED")]
        svc._update_job("redemption-red-3", status="done")
        assert calls == [("red-3", "reward-1", "CANCELED")]

        # Событие не-unfulfilled игнорируется (никаких PATCH-статусов).
        calls.clear()
        svc.handle_channel_points_redemption(
            _redemption("red-fulfilled", "уже закрыто", status="fulfilled")
        )
        assert calls == []

        # Сбой планировщика статуса не должен ломать очередь и счётчик errors.
        errors_before = svc.stats["errors"]

        def boom(_rid: str, _rew: str, _status: str) -> None:
            raise RuntimeError("schedule failed")

        svc._twitch.schedule_redemption_status = boom  # type: ignore[method-assign]
        svc.handle_channel_points_redemption(_redemption("red-4", "четвёртый"))
        job_id4 = svc.gen_queue.get_nowait().id
        svc._update_job(job_id4, status="error", error="fail")
        assert svc.stats["errors"] == errors_before
    finally:
        svc.users.close()


def test_update_redemption_status_guards_and_patch_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = _make_service(tmp_path)
    try:
        api = _FakeRewardsApi()
        api.general = [
            _reward_item("reward-1", "Моя"),
            _reward_item("reward-manual", "Ручная"),
        ]
        api.manageable = [_reward_item("reward-1", "Моя")]
        _install_fake_api(monkeypatch, api)
        _save_token(svc, FULL_CP_SCOPES)
        svc._twitch._manageable_reward_ids = None

        ok = asyncio.run(
            svc._twitch.update_redemption_status("red-1", "reward-1", "FULFILLED")
        )
        assert ok is True
        assert api.update_calls == [("4242", "reward-1", "red-1", "FULFILLED")]

        # Ручная награда: is_manageable=False -> PATCH не отправляется.
        api.update_calls.clear()
        svc.store.update({"channel_points": {"reward_id": "reward-manual"}})
        svc._twitch._manageable_reward_ids = None
        manual = asyncio.run(
            svc._twitch.update_redemption_status("red-2", "reward-manual", "CANCELED")
        )
        assert manual is False
        assert api.update_calls == []
        svc.store.update({"channel_points": {"reward_id": "reward-1"}})

        # Токен только с read (без manage) -> PATCH не отправляется.
        _save_token(svc, READ_CP_SCOPES)
        api.update_calls.clear()
        list_calls_before = len(api.list_calls)
        read_only = asyncio.run(
            svc._twitch.update_redemption_status("red-3", "reward-1", "CANCELED")
        )
        assert read_only is False
        assert api.update_calls == []
        assert len(api.list_calls) == list_calls_before

        # Ошибка Helix при PATCH -> False, warning в лог, errors не меняются.
        _save_token(svc, FULL_CP_SCOPES)
        svc._twitch._manageable_reward_ids = {"reward-1"}
        api.update_error = HelixError(403, "redemption already closed")
        errors_before = svc.stats["errors"]
        failed = asyncio.run(
            svc._twitch.update_redemption_status("red-4", "reward-1", "FULFILLED")
        )
        assert failed is False
        assert svc.stats["errors"] == errors_before
        logs = svc.ring_log.snapshot()
        assert any(
            item["level"] == "warning" and "[баллы]" in item["message"] for item in logs
        )
    finally:
        svc.users.close()
