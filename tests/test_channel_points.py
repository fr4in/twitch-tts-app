from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from helpers import create_stub_models

from tts_app.config import Config, ConfigStore
from tts_app.events import EventBus
from tts_app.server import create_app
from tts_app.service import TTSService
from tts_app.twitch.auth import REQUIRED_SCOPES
from tts_app.twitch.eventsub import HelixError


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


def test_config_channel_points_defaults_and_validation() -> None:
    defaults = Config()
    assert defaults.channel_points.enabled is False
    assert defaults.channel_points.reward_id == ""
    assert defaults.channel_points.reward_title == ""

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
        svc.users.set_user("viewer", level="whitelist", voice="irina", speak_nick=True, no_command=False)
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


def test_list_custom_rewards_maps_fields_and_propagates_helix_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = _make_service(tmp_path)
    try:
        now = time.time()
        client_id = svc.store.get().twitch_client_id
        svc.token_store.save(
            {
                "access_token": "access",
                "refresh_token": "refresh",
                "expires_at": now + 3600,
                "user_id": "42",
                "login": "tester",
                "scopes": [*REQUIRED_SCOPES, "channel:read:redemptions"],
                "client_id": client_id,
            }
        )

        class FakeManager:
            def __init__(self, *args, **kwargs) -> None:
                pass

            async def ensure_valid(self) -> dict[str, Any]:
                return {"access_token": "access", "user_id": "42"}

            async def force_refresh(self) -> dict[str, Any]:
                return await self.ensure_valid()

        state: dict[str, Any] = {"error": None}

        class FakeApi:
            def __init__(self, client_id: str) -> None:
                self.client_id = client_id

            async def get_user_by_login(self, login: str, access_token: str) -> dict[str, Any]:
                assert login == "testchan"
                return {"id": "4242", "login": "testchan"}

            async def list_custom_rewards(
                self, broadcaster_id: str, access_token: str
            ) -> list[dict[str, Any]]:
                assert broadcaster_id == "4242"
                if state["error"] is not None:
                    raise state["error"]
                return [
                    {
                        "id": "reward-1",
                        "title": "Озвучка сообщения",
                        "cost": 500,
                        "prompt": "Введите текст",
                        "is_user_input_required": True,
                        "is_enabled": True,
                        "is_paused": False,
                        "broadcaster_name": "ShouldNotLeak",
                    },
                    {
                        "id": "reward-2",
                        "title": "Без текста",
                        "cost": 1000,
                        "is_user_input_required": False,
                    },
                ]

        monkeypatch.setattr("tts_app.twitch_runner.TokenManager", FakeManager)
        monkeypatch.setattr("tts_app.twitch_runner.TwitchApi", FakeApi)

        rewards = asyncio.run(svc.channel_point_rewards())
        assert rewards == [
            {
                "id": "reward-1",
                "title": "Озвучка сообщения",
                "cost": 500,
                "prompt": "Введите текст",
                "is_user_input_required": True,
                "is_enabled": True,
                "is_paused": False,
            },
            {
                "id": "reward-2",
                "title": "Без текста",
                "cost": 1000,
                "prompt": "",
                "is_user_input_required": False,
                "is_enabled": True,
                "is_paused": False,
            },
        ]

        state["error"] = HelixError(403, "forbidden")
        with pytest.raises(HelixError) as exc:
            asyncio.run(svc.channel_point_rewards())
        assert exc.value.status_code == 403

        # Старый токен без channel:read:redemptions не получает доступ к наградам.
        svc.token_store.save(
            {
                "access_token": "access",
                "refresh_token": "refresh",
                "expires_at": now + 3600,
                "user_id": "42",
                "login": "tester",
                "scopes": list(REQUIRED_SCOPES),
                "client_id": client_id,
            }
        )
        with pytest.raises(ValueError, match="Нет доступа"):
            asyncio.run(svc.channel_point_rewards())
    finally:
        svc.users.close()


def test_channel_points_rewards_api_maps_403_and_payload(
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
                    }
                ]

            monkeypatch.setattr(svc, "channel_point_rewards", ok_rewards)
            response = client.get("/api/channel_points/rewards")
            assert response.status_code == 200
            assert response.json()["rewards"][0]["is_user_input_required"] is True

            async def forbidden_rewards() -> list[dict[str, Any]]:
                raise HelixError(403, "forbidden")

            monkeypatch.setattr(svc, "channel_point_rewards", forbidden_rewards)
            forbidden = client.get("/api/channel_points/rewards")
            assert forbidden.status_code == 403
            detail = forbidden.json()["detail"]
            assert "компаньонам и партнёрам Twitch" in detail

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
    finally:
        svc.users.close()
