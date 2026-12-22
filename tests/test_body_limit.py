from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from tts_app.body_limit import RequestBodyLimitMiddleware
from tts_app.server import create_app


def _run_middleware(messages: list[dict] | None, *, path: str = "/api/config", method: str = "POST", limit: int = 10, headers: list[tuple[bytes, bytes]] | None = None):
    received_bodies: list[bytes] = []
    sent: list[dict] = []
    app_called = False

    async def app(scope, receive, send):
        nonlocal app_called
        app_called = True
        chunks: list[bytes] = []
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            chunks.append(message.get("body") or b"")
            if not message.get("more_body", False):
                break
        received_bodies.append(b"".join(chunks))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    async def send(message):
        sent.append(message)

    pending = list(messages or [])
    index = 0

    async def receive():
        nonlocal index
        if index < len(pending):
            message = pending[index]
            index += 1
            return message
        return {"type": "http.disconnect"}

    middleware = RequestBodyLimitMiddleware(app, max_bytes=limit)
    scope = {
        "type": "http",
        "path": path,
        "method": method,
        "headers": headers or [],
    }
    asyncio.run(middleware(scope, receive, send))
    status = next((m["status"] for m in sent if m["type"] == "http.response.start"), None)
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return app_called, received_bodies, status, body


def test_body_limit_passes_small_chunked_body() -> None:
    called, bodies, status, _ = _run_middleware(
        [
            {"type": "http.request", "body": b"1234", "more_body": True},
            {"type": "http.request", "body": b"5678", "more_body": False},
        ]
    )
    assert called is True
    assert bodies == [b"12345678"]
    assert status == 200


def test_body_limit_rejects_chunked_body_over_limit() -> None:
    called, bodies, status, body = _run_middleware(
        [
            {"type": "http.request", "body": b"12345", "more_body": True},
            {"type": "http.request", "body": b"678901", "more_body": False},
        ]
    )
    assert called is False
    assert bodies == []
    assert status == 413
    assert "Слишком большой" in body.decode("utf-8")


def test_body_limit_rejects_content_length_over_limit_and_invalid_header() -> None:
    called, _, status, _ = _run_middleware([], headers=[(b"content-length", b"11")])
    assert called is False
    assert status == 413

    for raw in (b"abc", b"-5", b"+10", b"1_000", b""):
        called, _, status, _ = _run_middleware([], headers=[(b"content-length", raw)])
        assert called is False
        assert status == 400

    called, _, status, _ = _run_middleware(
        [{"type": "http.request", "body": b"12345", "more_body": False}],
        headers=[(b"content-length", b"5"), (b"content-length", b"5")],
    )
    assert called is True and status == 200

    called, _, status, _ = _run_middleware(
        [],
        headers=[(b"content-length", b"5"), (b"content-length", b"6")],
    )
    assert called is False
    assert status == 400


def test_body_limit_handles_disconnect_without_calling_app() -> None:
    called, bodies, status, body = _run_middleware(
        [
            {"type": "http.request", "body": b"12", "more_body": True},
            {"type": "http.disconnect"},
        ]
    )
    assert called is False
    assert bodies == []
    assert status is None
    assert body == b""


def test_body_limit_ignores_get_and_non_api() -> None:
    called, bodies, status, _ = _run_middleware(
        [{"type": "http.request", "body": b"123456789012345", "more_body": False}],
        method="GET",
    )
    assert called is True
    assert bodies == [b"123456789012345"]
    assert status == 200

    called, bodies, status, _ = _run_middleware(
        [{"type": "http.request", "body": b"123456789012345", "more_body": False}],
        path="/overlay",
    )
    assert called is True
    assert status == 200


def test_api_rejects_oversized_chunked_body(service) -> None:
    with TestClient(create_app(service), headers={"X-TTS-Token": service.api_token}) as client:
        def chunks():
            for _ in range(30):
                yield b"x" * 50_000

        response = client.patch(
            "/api/config",
            content=chunks(),
            headers={"content-type": "application/json"},
        )
        assert response.status_code == 413
        assert "Слишком большой" in response.json()["detail"]


def test_api_rejects_oversized_content_length(service) -> None:
    with TestClient(create_app(service), headers={"X-TTS-Token": service.api_token}) as client:
        response = client.patch(
            "/api/config",
            content=b"x" * 1_100_000,
            headers={"content-type": "application/json"},
        )
        assert response.status_code == 413


def test_api_auth_runs_before_body_limit(service) -> None:
    with TestClient(create_app(service)) as client:
        response = client.patch(
            "/api/config",
            content=b"x" * 2_000_000,
            headers={"content-type": "application/json"},
        )
        assert response.status_code == 401
