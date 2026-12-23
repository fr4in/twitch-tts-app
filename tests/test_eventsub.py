from __future__ import annotations

import asyncio
import json

import pytest

from tts_app.twitch import eventsub as eventsub_module
from tts_app.twitch.auth import AuthError
from tts_app.twitch.eventsub import EVENTSUB_URL, EventSubClient, _validate_reconnect_url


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
