from __future__ import annotations

import asyncio
import json

import pytest

from tts_app.twitch import eventsub as eventsub_module
from tts_app.twitch.auth import REQUIRED_SCOPES, AuthError
from tts_app.twitch.eventsub import (
    EVENTSUB_URL,
    EventSubClient,
    HelixError,
    _validate_reconnect_url,
)


class _FakeWS:
    def __init__(self, messages: list, events: list[tuple], name: str) -> None:
        self.messages = list(messages)
        self.events = events
        self.name = name
        self.closed = False

    async def __aenter__(self):
        self.events.append(("enter", self.name))
        return self

    async def __aexit__(self, *exc):
        self.closed = True
        self.events.append(("close", self.name))
        return False

    async def recv(self):
        if not self.messages:
            await asyncio.Event().wait()
        item = self.messages.pop(0)
        if isinstance(item, BaseException):
            raise item
        return json.dumps(item) if isinstance(item, dict) else item


class _TokenManager:
    async def ensure_valid(self) -> dict:
        return {"access_token": "tok", "user_id": "1"}

    async def force_refresh(self) -> dict:
        return await self.ensure_valid()


def _welcome(session_id: str = "s1") -> dict:
    return {
        "metadata": {"message_type": "session_welcome"},
        "payload": {"session": {"id": session_id, "keepalive_timeout_seconds": 10}},
    }


def _reconnect(url: str) -> dict:
    return {
        "metadata": {"message_type": "session_reconnect"},
        "payload": {"session": {"reconnect_url": url}},
    }


def _revocation() -> dict:
    return {
        "metadata": {"message_type": "revocation"},
        "payload": {
            "subscription": {"type": "channel.chat.message", "status": "authorization_revoked"}
        },
    }


def test_validate_reconnect_url_allows_only_twitch_wss() -> None:
    good = "wss://eventsub.wss.twitch.tv/ws?session=next-1"
    assert _validate_reconnect_url(good) == good
    assert _validate_reconnect_url("wss://eu.wss.twitch.tv/ws?session=1") == (
        "wss://eu.wss.twitch.tv/ws?session=1"
    )
    for bad in (
        "",
        "ws://eventsub.wss.twitch.tv/ws",
        "wss://evil.example/ws",
        "wss://eventsub.wss.twitch.tv.evil.example/ws",
        "wss://evil.twitch.tv/ws",
        "wss://eventsub.ws.twitch.tv/ws",
        "https://eventsub.wss.twitch.tv/ws",
        "wss://user:pass@eventsub.wss.twitch.tv/ws",
        "wss://eventsub.wss.twitch.tv:444/ws",
    ):
        with pytest.raises(ConnectionError):
            _validate_reconnect_url(bad)


def test_session_reconnect_is_iterative_and_old_socket_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    redirect = "wss://eventsub.wss.twitch.tv/ws?session=next-1"

    async def scenario() -> None:
        events: list[tuple] = []
        opened: list[_FakeWS] = []
        call_index = 0
        subscriptions: list[str] = []

        async def fake_open(url: str, **kwargs):
            nonlocal call_index
            call_index += 1
            name = "first" if call_index == 1 else "second"
            messages = (
                [_welcome("s1"), _reconnect(redirect)]
                if call_index == 1
                else [_welcome("s2")]
            )
            events.append(("open", name, url))
            ws = _FakeWS(messages, events, name)
            opened.append(ws)
            return ws

        monkeypatch.setattr(eventsub_module, "_open_ws", fake_open)
        client = EventSubClient(_TokenManager(), "cid", "testchan", lambda _event: None)

        async def fake_subscribe(session_id: str, tokens: dict) -> None:
            subscriptions.append(session_id)
            events.append(("subscribe", session_id))

        monkeypatch.setattr(client, "_subscribe", fake_subscribe)
        task = asyncio.create_task(client.run())
        for _ in range(100):
            if len(opened) == 2 and client.state == "connected":
                break
            await asyncio.sleep(0.01)
        assert len(opened) == 2
        assert subscriptions == ["s1"]  # на reconnect повторно не подписываемся
        assert opened[0].closed is True
        assert events[0] == ("open", "first", EVENTSUB_URL)
        assert events.index(("close", "first")) < events.index(("open", "second", redirect))
        assert client.state == "connected"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


def test_invalid_reconnect_url_is_rejected_without_second_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        calls = 0
        events: list[tuple] = []
        sleeps: list[float] = []

        async def fake_open(url: str, **kwargs):
            nonlocal calls
            calls += 1
            return _FakeWS([_welcome("s1"), _reconnect("wss://evil.example/ws")], events, "first")

        async def fake_sleep(delay: float) -> None:
            sleeps.append(float(delay))
            raise asyncio.CancelledError()

        monkeypatch.setattr(eventsub_module, "_open_ws", fake_open)
        monkeypatch.setattr(eventsub_module.asyncio, "sleep", fake_sleep)
        client = EventSubClient(_TokenManager(), "cid", "testchan", lambda _event: None)

        async def fake_subscribe(session_id: str, tokens: dict) -> None:
            return None

        monkeypatch.setattr(client, "_subscribe", fake_subscribe)
        with pytest.raises(asyncio.CancelledError):
            await client.run()
        assert calls == 1
        assert client.state == "reconnecting"
        assert len(sleeps) == 1
        assert 1.0 <= sleeps[0] <= 1.25

    asyncio.run(scenario())


def test_revocation_stops_client_without_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        calls = 0
        events: list[tuple] = []

        async def fake_open(url: str, **kwargs):
            nonlocal calls
            calls += 1
            return _FakeWS([_welcome("s1"), _revocation()], events, "first")

        monkeypatch.setattr(eventsub_module, "_open_ws", fake_open)
        client = EventSubClient(_TokenManager(), "cid", "testchan", lambda _event: None)

        async def fake_subscribe(session_id: str, tokens: dict) -> None:
            return None

        monkeypatch.setattr(client, "_subscribe", fake_subscribe)
        with pytest.raises(AuthError, match="отозвана"):
            await client.run()
        assert calls == 1
        assert client.state == "unauthorized"
        assert any(evt[0] == "close" for evt in events)

    asyncio.run(scenario())


def test_subscribe_reports_broadcaster_id() -> None:
    async def scenario() -> None:
        client = EventSubClient(_TokenManager(), "cid", "testchan", lambda _event: None)
        seen: list[str] = []
        client.on_broadcaster_id = seen.append

        async def fake_get_user(login: str, access_token: str) -> dict:
            assert login == "testchan"
            return {"id": "4242", "login": "testchan"}

        async def fake_subscription(*args, **kwargs) -> dict:
            return {"data": []}

        client.api.get_user_by_login = fake_get_user  # type: ignore[method-assign]
        client.api.create_eventsub_subscription = fake_subscription  # type: ignore[method-assign]
        await client._subscribe("sess-1", {"access_token": "tok", "user_id": "7"})
        assert seen == ["4242"]
        assert client.broadcaster_user_id == "4242"

    asyncio.run(scenario())


def _points_notification(event: dict, message_id: str = "p1") -> dict:
    return {
        "metadata": {"message_type": "notification", "message_id": message_id},
        "payload": {
            "subscription": {
                "type": "channel.channel_points_custom_reward_redemption.add"
            },
            "event": event,
        },
    }


def test_subscribe_creates_channel_points_subscription_for_selected_reward() -> None:
    async def scenario() -> None:
        client = EventSubClient(
            _TokenManager(),
            "cid",
            "testchan",
            lambda _event: None,
            channel_points_enabled=True,
            channel_points_reward_id="reward-1",
            on_redemption=lambda _event: None,
        )
        calls: list[tuple[str, str, dict, str]] = []

        async def fake_get_user(login: str, access_token: str) -> dict:
            assert login == "testchan"
            return {"id": "4242", "login": "testchan"}

        async def fake_subscription(
            access_token: str, sub_type: str, version: str, condition: dict, session_id: str
        ) -> dict:
            calls.append((sub_type, version, dict(condition), session_id))
            return {"data": []}

        client.api.get_user_by_login = fake_get_user  # type: ignore[method-assign]
        client.api.create_eventsub_subscription = fake_subscription  # type: ignore[method-assign]
        tokens = {
            "access_token": "tok",
            "user_id": "4242",
            "scopes": [*REQUIRED_SCOPES, "channel:read:redemptions"],
        }
        await client._subscribe("sess-1", tokens)
        assert calls == [
            (
                "channel.chat.message",
                "1",
                {"broadcaster_user_id": "4242", "user_id": "4242"},
                "sess-1",
            ),
            (
                "channel.channel_points_custom_reward_redemption.add",
                "1",
                {"broadcaster_user_id": "4242", "reward_id": "reward-1"},
                "sess-1",
            ),
        ]
        assert client.channel_points_subscribed is True

    asyncio.run(scenario())


def test_points_subscription_requires_broadcaster_account() -> None:
    async def scenario() -> None:
        calls: list[tuple[str, dict]] = []

        async def fake_get_user(login: str, access_token: str) -> dict:
            return {"id": "4242", "login": "testchan"}

        async def fake_subscription(
            access_token: str, sub_type: str, version: str, condition: dict, session_id: str
        ) -> dict:
            calls.append((sub_type, dict(condition)))
            return {"data": []}

        client = EventSubClient(
            _TokenManager(),
            "cid",
            "testchan",
            lambda _event: None,
            channel_points_enabled=True,
            channel_points_reward_id="reward-1",
            on_redemption=lambda _event: None,
        )
        client.api.get_user_by_login = fake_get_user  # type: ignore[method-assign]
        client.api.create_eventsub_subscription = fake_subscription  # type: ignore[method-assign]
        tokens = {
            "access_token": "tok",
            "user_id": "777",
            "scopes": [*REQUIRED_SCOPES, "channel:read:redemptions"],
        }
        await client._subscribe("sess-1", tokens)
        assert calls == [
            (
                "channel.chat.message",
                {"broadcaster_user_id": "4242", "user_id": "777"},
            )
        ]
        assert client.channel_points_subscribed is False

    asyncio.run(scenario())


def test_points_subscription_requires_scope_and_failure_does_not_break_chat() -> None:
    async def scenario() -> None:
        base_tokens = {"access_token": "tok", "user_id": "4242", "scopes": list(REQUIRED_SCOPES)}
        calls: list[str] = []

        async def fake_get_user(login: str, access_token: str) -> dict:
            return {"id": "4242", "login": "testchan"}

        async def fake_subscription(
            access_token: str, sub_type: str, version: str, condition: dict, session_id: str
        ) -> dict:
            calls.append(sub_type)
            if sub_type == "channel.channel_points_custom_reward_redemption.add":
                raise HelixError(403, "missing scope")
            return {"data": []}

        client = EventSubClient(
            _TokenManager(),
            "cid",
            "testchan",
            lambda _event: None,
            channel_points_enabled=True,
            channel_points_reward_id="reward-1",
            on_redemption=lambda _event: None,
        )
        client.api.get_user_by_login = fake_get_user  # type: ignore[method-assign]
        client.api.create_eventsub_subscription = fake_subscription  # type: ignore[method-assign]
        await client._subscribe("sess-1", base_tokens)
        assert calls == ["channel.chat.message"]
        assert client.channel_points_subscribed is False

        calls.clear()
        tokens = {
            "access_token": "tok",
            "user_id": "4242",
            "scopes": [*REQUIRED_SCOPES, "channel:read:redemptions"],
        }
        await client._subscribe("sess-1", tokens)
        assert calls == [
            "channel.chat.message",
            "channel.channel_points_custom_reward_redemption.add",
        ]
        assert client.channel_points_subscribed is False

    asyncio.run(scenario())


def test_eventsub_routes_redemptions_with_dedup_and_reward_filter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        chat_events: list[dict] = []
        redemptions: list[dict] = []
        messages = [
            _welcome("s1"),
            {
                "metadata": {"message_type": "notification", "message_id": "m1"},
                "payload": {
                    "subscription": {"type": "channel.chat.message"},
                    "event": {"chatter_user_login": "viewer", "message": {"text": "!tts раз"}},
                },
            },
            {
                "metadata": {"message_type": "notification", "message_id": "m1"},
                "payload": {
                    "subscription": {"type": "channel.chat.message"},
                    "event": {"chatter_user_login": "viewer", "message": {"text": "!tts дубль"}},
                },
            },
            {
                "metadata": {"message_type": "notification", "message_id": "echo-1"},
                "payload": {
                    "subscription": {"type": "channel.chat.message"},
                    "event": {
                        "chatter_user_login": "viewer",
                        "message": {"text": "дубль награды из чата"},
                        "channel_points_custom_reward_id": "reward-1",
                    },
                },
            },
            _points_notification(
                {
                    "id": "redemption-1",
                    "status": "unfulfilled",
                    "user_login": "viewer",
                    "user_input": "привет",
                    "reward": {"id": "other-reward", "title": "Чужая"},
                },
                message_id="p-wrong",
            ),
            _points_notification(
                {
                    "id": "redemption-2",
                    "status": "unfulfilled",
                    "user_login": "viewer",
                    "user_input": "привет",
                    "reward": {"id": "reward-1", "title": "Озвучка"},
                },
                message_id="p1",
            ),
            _points_notification(
                {
                    "id": "redemption-2",
                    "status": "unfulfilled",
                    "user_login": "viewer",
                    "user_input": "привет",
                    "reward": {"id": "reward-1", "title": "Озвучка"},
                },
                message_id="p1",
            ),
        ]

        async def fake_open(url: str, **kwargs):
            return _FakeWS(messages, [], "ws")

        monkeypatch.setattr(eventsub_module, "_open_ws", fake_open)
        client = EventSubClient(
            _TokenManager(),
            "cid",
            "testchan",
            chat_events.append,
            channel_points_enabled=True,
            channel_points_reward_id="reward-1",
            on_redemption=redemptions.append,
        )

        async def fake_subscribe(session_id: str, tokens: dict) -> None:
            return None

        monkeypatch.setattr(client, "_subscribe", fake_subscribe)
        task = asyncio.create_task(client.run())
        for _ in range(100):
            if len(chat_events) >= 1 and len(redemptions) >= 1:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert [event["message"]["text"] for event in chat_events] == ["!tts раз"]
        assert [event["id"] for event in redemptions] == ["redemption-2"]

    asyncio.run(scenario())


def test_points_revocation_does_not_stop_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        messages = [
            _welcome("s1"),
            {
                "metadata": {"message_type": "revocation"},
                "payload": {
                    "subscription": {
                        "type": "channel.channel_points_custom_reward_redemption.add",
                        "status": "authorization_revoked",
                    }
                },
            },
        ]

        async def fake_open(url: str, **kwargs):
            return _FakeWS(messages, [], "ws")

        monkeypatch.setattr(eventsub_module, "_open_ws", fake_open)
        client = EventSubClient(
            _TokenManager(),
            "cid",
            "testchan",
            lambda _event: None,
            channel_points_enabled=True,
            channel_points_reward_id="reward-1",
            on_redemption=lambda _event: None,
        )

        async def fake_subscribe(session_id: str, tokens: dict) -> None:
            client.channel_points_subscribed = True

        monkeypatch.setattr(client, "_subscribe", fake_subscribe)
        task = asyncio.create_task(client.run())
        for _ in range(50):
            if client.state == "connected" and not client.channel_points_subscribed:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.02)
        assert not task.done()
        assert client.state == "connected"
        assert client.channel_points_subscribed is False
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


def test_reconnect_loop_without_welcome_is_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        calls = 0
        sleeps: list[float] = []
        redirect = "wss://eventsub.wss.twitch.tv/ws?session=loop"

        async def fake_open(url: str, **kwargs):
            nonlocal calls
            calls += 1
            return _FakeWS([_reconnect(redirect)], [], f"ws{calls}")

        async def fake_sleep(delay: float) -> None:
            sleeps.append(float(delay))
            raise asyncio.CancelledError()

        monkeypatch.setattr(eventsub_module, "_open_ws", fake_open)
        monkeypatch.setattr(eventsub_module.asyncio, "sleep", fake_sleep)
        client = EventSubClient(_TokenManager(), "cid", "testchan", lambda _event: None)

        async def fake_subscribe(session_id: str, tokens: dict) -> None:
            return None

        monkeypatch.setattr(client, "_subscribe", fake_subscribe)
        with pytest.raises(asyncio.CancelledError):
            await client.run()
        assert calls == eventsub_module.MAX_RECONNECTS_WITHOUT_WELCOME + 1
        assert client.state == "reconnecting"
        assert sleeps

    asyncio.run(scenario())
