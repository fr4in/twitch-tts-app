from __future__ import annotations

import asyncio

from tts_app import desktop


def test_cleanup_stops_server_before_launching_update_install(monkeypatch) -> None:
    calls: list[str] = []

    class _Hotkeys:
        def stop(self) -> None:
            calls.append("hotkeys")

    class _Server:
        def stop(self) -> None:
            calls.append("server")

    monkeypatch.setattr(desktop, "_install_ready_update_on_exit", lambda _service: calls.append("update"))
    desktop._cleanup(object(), _Hotkeys(), _Server())
    assert calls == ["hotkeys", "server", "update"]


def test_schedule_closes_coroutine_when_loop_rejects(monkeypatch) -> None:
    class _Loop:
        def is_running(self) -> bool:
            return True

    class _Log:
        def __init__(self) -> None:
            self.messages: list[str] = []

        def warning(self, message: str, *args) -> None:
            self.messages.append(message % args)

    class _Service:
        _loop = _Loop()
        log = _Log()

    created = []

    def factory():
        coro = asyncio.sleep(0)
        created.append(coro)
        return coro

    def fail_run_coroutine_threadsafe(coro, loop):
        raise RuntimeError("Event loop is closed")

    monkeypatch.setattr(desktop.asyncio, "run_coroutine_threadsafe", fail_run_coroutine_threadsafe)
    service = _Service()
    desktop._schedule(service, factory)
    assert len(created) == 1
    assert created[0].cr_frame is None
    assert any("остановлен" in message for message in service.log.messages)
