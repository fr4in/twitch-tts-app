from __future__ import annotations

import asyncio
import logging

import pytest

from tts_app.twitch.auth import AuthError
from tts_app.twitch.irc_first_msg import (
    FirstMsgResolver,
    IrcChatMessage,
    IrcFirstMsgClient,
    parse_irc_line,
    parse_privmsg,
    parse_tags,
)

PRIVMSG_FIRST = (
    "@badge-info=;badges=;first-msg=1;id=11111111-2222-3333-4444-555555555555;"
    "tmi-sent-ts=1700000000123 :Viewer!viewer@viewer.tmi.twitch.tv "
    "PRIVMSG #testchan :Привет :мир!"
)


def make_event(message_id: str = "11111111-2222-3333-4444-555555555555", nick: str = "viewer", text: str = "Привет :мир!") -> dict:
    return {
        "message_id": message_id,
        "chatter_user_login": nick,
        "chatter_user_name": nick,
        "message": {"text": text, "fragments": []},
        "badges": [],
    }


def test_parse_tags_and_irc_line() -> None:
    tags = parse_tags(r"first-msg=1;id=abc\sdef;msg=Hello\sworld\:x\\y")
    assert tags["first-msg"] == "1"
    assert tags["id"] == "abc def"
    assert tags["msg"] == "Hello world;x\\y"

    parsed = parse_irc_line(PRIVMSG_FIRST)
    assert parsed["command"] == "PRIVMSG"
    assert parsed["params"] == ["#testchan"]
    assert parsed["trailing"] == "Привет :мир!"
    assert parsed["tags"]["first-msg"] == "1"

    ping = parse_irc_line("PING :tmi.twitch.tv")
    assert ping["command"] == "PING" and ping["trailing"] == "tmi.twitch.tv"


def test_parse_privmsg_first_msg_true_false_and_ignore_others() -> None:
    first = parse_privmsg(PRIVMSG_FIRST)
    assert first is not None
    assert first.message_id == "11111111-2222-3333-4444-555555555555"
    assert first.nick == "viewer"
    assert first.channel == "testchan"
    assert first.first_msg is True
    assert first.text == "Привет :мир!"
    assert first.sent_ts == pytest.approx(1700000000.123)

    not_first = parse_privmsg(
        "@first-msg=0;id=abc :bob!bob@bob.tmi.twitch.tv PRIVMSG #testchan :привет"
    )
    assert not_first is not None
    assert not_first.first_msg is False
    assert not_first.nick == "bob"

    assert parse_privmsg("PING :tmi.twitch.tv") is None
    assert parse_privmsg(":tmi.twitch.tv 001 testbot :Welcome") is None


def test_resolver_matches_irc_first_then_eventsub() -> None:
    resolver = FirstMsgResolver()
    resolver.record(
        IrcChatMessage(
            message_id="11111111-2222-3333-4444-555555555555",
            nick="viewer",
            text="Привет :мир!",
            first_msg=True,
            channel="testchan",
        )
    )
    assert asyncio.run(resolver.resolve_event(make_event(), timeout=0.05)) is True
    # Запись уже использована — повторно не считается.
    assert asyncio.run(resolver.resolve_event(make_event(), timeout=0.0)) is False


def test_resolver_eventsub_waits_for_irc_and_ignores_first_msg_false() -> None:
    async def scenario() -> None:
        resolver = FirstMsgResolver()
        resolver.set_connected(True)
        task = asyncio.create_task(resolver.resolve_event(make_event(message_id="m-wait"), timeout=1.0))
        await asyncio.sleep(0.05)
        assert not task.done()
        resolver.record(IrcChatMessage("m-wait", "viewer", "Привет :мир!", True))
        assert await task is True

        resolver.record(IrcChatMessage("m-second", "viewer", "Привет :мир!", False))
        assert await resolver.resolve_event(make_event(message_id="m-second"), timeout=0.2) is False

    asyncio.run(scenario())


def test_resolver_timeout_when_irc_connected_and_no_entries() -> None:
    async def scenario() -> None:
        resolver = FirstMsgResolver()
        resolver.set_connected(True)
        started = asyncio.get_running_loop().time()
        result = await resolver.resolve_event(make_event(message_id="missing"), timeout=0.05)
        elapsed = asyncio.get_running_loop().time() - started
        assert result is False
        assert 0.03 <= elapsed < 0.5

        # Если IRC не подключён — не ждём таймаут впустую.
        resolver.set_connected(False)
        started = asyncio.get_running_loop().time()
        assert await resolver.resolve_event(make_event(message_id="missing2"), timeout=1.0) is False
        assert asyncio.get_running_loop().time() - started < 0.1

    asyncio.run(scenario())


def test_resolver_text_fallback_and_ttl() -> None:
    async def scenario() -> None:
        resolver = FirstMsgResolver(ttl=0.05)
        # id не совпал/пустой — запасное сопоставление по нику и тексту.
        resolver.record(IrcChatMessage("", "viewer", "Привет :мир!", True))
        assert await resolver.resolve_event(make_event(message_id="other-id"), timeout=0.0) is True

        resolver.record(IrcChatMessage("m-exp", "viewer", "Привет :мир!", True))
        await asyncio.sleep(0.08)
        assert await resolver.resolve_event(make_event(message_id="m-exp"), timeout=0.0) is False
        assert resolver.pending_count() == 0

    asyncio.run(scenario())


class _FakeWS:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.incoming: asyncio.Queue[str] = asyncio.Queue()

    def feed(self, *lines: str) -> None:
        for line in lines:
            self.incoming.put_nowait(line)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def send(self, data: str) -> None:
        self.sent.append(str(data))

    async def recv(self) -> str:
        return await self.incoming.get()


class _FakeTokenManager:
    def __init__(self, token: str = "tok-secret-123", login: str = "testbot") -> None:
        self.token = token
        self.login = login

    async def ensure_valid(self) -> dict:
        return {"access_token": self.token, "login": self.login}

    async def force_refresh(self) -> dict:
        return await self.ensure_valid()


def test_irc_client_handshake_ping_and_first_msg(caplog: pytest.LogCaptureFixture) -> None:
    async def scenario() -> None:
        caplog.set_level(logging.INFO)
        resolver = FirstMsgResolver()
        ws = _FakeWS()
        ws.feed(
            ":tmi.twitch.tv CAP * ACK :twitch.tv/tags twitch.tv/commands",
            ":testbot!testbot@testbot.tmi.twitch.tv JOIN #testchan",
            "PING :tmi.twitch.tv",
            PRIVMSG_FIRST,
        )
        connect_kwargs: dict = {}
        states: list[tuple[str, str]] = []

        async def fake_connect(*args, **kwargs):
            connect_kwargs.update(kwargs)
            return ws

        client = IrcFirstMsgClient(
            _FakeTokenManager(),
            "testchan",
            resolver,
            url="wss://irc.example",
            connect_fn=fake_connect,
            on_state=lambda state, message: states.append((state, message)),
        )
        task = asyncio.create_task(client.run())
        for _ in range(50):
            if resolver.connected and any(item.startswith("PONG") for item in ws.sent):
                break
            await asyncio.sleep(0.01)
        assert resolver.connected is True
        assert ws.sent[:4] == [
            "CAP REQ :twitch.tv/tags twitch.tv/commands",
            "PASS oauth:tok-secret-123",
            "NICK testbot",
            "JOIN #testchan",
        ]
        assert "PONG :tmi.twitch.tv" in ws.sent
        assert connect_kwargs["ping_interval"] == 20
        assert connect_kwargs["ping_timeout"] == 20
        assert [state for state, _ in states][:2] == ["connecting", "connected"]
        assert await resolver.resolve_event(make_event(), timeout=0.1) is True
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert resolver.connected is False
        # Токен не должен попадать в логи.
        assert "tok-secret-123" not in caplog.text

    asyncio.run(scenario())


def test_irc_client_resets_backoff_after_successful_join(monkeypatch: pytest.MonkeyPatch) -> None:
    from tts_app.twitch import irc_first_msg as irc_module

    class _RecvErrorWS(_FakeWS):
        async def recv(self) -> str:
            if self.incoming.empty():
                raise ConnectionError("no close frame received or sent")
            return await self.incoming.get()

    async def scenario() -> list[float]:
        real_sleep = asyncio.sleep
        sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleeps.append(float(delay))
            await real_sleep(0)

        monkeypatch.setattr(irc_module.asyncio, "sleep", fake_sleep)
        resolver = FirstMsgResolver()
        connect_calls = 0
        joined_ws = _RecvErrorWS()
        joined_ws.feed(":testbot!testbot@testbot.tmi.twitch.tv JOIN #testchan")

        async def fake_connect(*args, **kwargs):
            nonlocal connect_calls
            connect_calls += 1
            if connect_calls == 1:
                raise ConnectionError("fail-1")
            if connect_calls == 2:
                raise ConnectionError("fail-2")
            if connect_calls == 3:
                return joined_ws
            raise asyncio.CancelledError()

        states: list[str] = []
        client = IrcFirstMsgClient(
            _FakeTokenManager(),
            "testchan",
            resolver,
            url="wss://irc.example",
            connect_fn=fake_connect,
            on_state=lambda state, _message: states.append(state),
        )
        task = asyncio.create_task(client.run())
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert states[:5] == ["connecting", "reconnecting", "reconnecting", "connected", "reconnecting"]
        return sleeps

    sleeps = asyncio.run(scenario())
    # Две первые неудачи: 1 → 2; после реального JOIN и обрыва backoff снова 1.
    assert sleeps[:3] == [1.0, 2.0, 1.0]


def test_irc_client_handles_auth_failure_and_reconnect_notice() -> None:
    async def scenario() -> None:
        resolver = FirstMsgResolver()
        client = IrcFirstMsgClient(_FakeTokenManager(), "testchan", resolver)
        ws = _FakeWS()
        with pytest.raises(AuthError, match="chat:read"):
            await client._handle_line(ws, ":tmi.twitch.tv NOTICE * :Login authentication failed", "testbot")
        with pytest.raises(ConnectionError):
            await client._handle_line(ws, ":tmi.twitch.tv RECONNECT", "testbot")

    asyncio.run(scenario())


def test_irc_client_rejects_unsafe_channel_and_outgoing_control_chars() -> None:
    resolver = FirstMsgResolver()
    with pytest.raises(ValueError):
        IrcFirstMsgClient(_FakeTokenManager(), "bad\r\nJOIN #evil", resolver)
    with pytest.raises(ValueError):
        IrcFirstMsgClient(_FakeTokenManager(), "bad channel", resolver)

    async def scenario() -> None:
        client = IrcFirstMsgClient(_FakeTokenManager(), "testchan", resolver)
        connect_called = False

        async def fake_connect(*args, **kwargs):
            nonlocal connect_called
            connect_called = True
            raise AssertionError("connect не должен вызываться с CRLF в токене")

        client._connect_fn = fake_connect
        with pytest.raises(AuthError):
            await client._connect_loop({"access_token": "tok\r\nQUIT", "login": "testbot"})
        assert connect_called is False

        ws = _FakeWS()
        with pytest.raises(ConnectionError):
            await client._handle_line(ws, "PING :tmi.twitch.tv\rQUIT", "testbot")
        assert ws.sent == []

    asyncio.run(scenario())


def test_irc_token_with_control_chars_stops_as_unauthorized() -> None:
    class _BadTokenManager:
        async def ensure_valid(self) -> dict:
            return {"access_token": "tok\r\nQUIT", "login": "testbot"}

    states: list[str] = []
    client = IrcFirstMsgClient(
        _BadTokenManager(),
        "testchan",
        FirstMsgResolver(),
        on_state=lambda state, _message: states.append(state),
    )
    asyncio.run(client.run())
    assert states == ["connecting", "unauthorized"]


def test_irc_client_stops_on_auth_error_without_retry_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    class _AuthFailManager:
        async def ensure_valid(self) -> dict:
            raise AuthError("нужен повторный вход")

    states: list[str] = []

    async def fail_sleep(_delay: float) -> None:
        raise AssertionError("AuthError не должен приводить к бесконечному retry")

    from tts_app.twitch import irc_first_msg as irc_module

    monkeypatch.setattr(irc_module.asyncio, "sleep", fail_sleep)
    client = IrcFirstMsgClient(
        _AuthFailManager(),
        "testchan",
        FirstMsgResolver(),
        on_state=lambda state, _message: states.append(state),
    )
    asyncio.run(client.run())
    assert states == ["connecting", "unauthorized"]
