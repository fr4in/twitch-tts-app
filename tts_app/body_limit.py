"""Ограничение фактического размера тела запросов к локальному API.

Проверки одного заголовка Content-Length недостаточно: при Transfer-Encoding:
chunked (или подменённом заголовке) сервер должен считать реально полученные
байты и обрывать запрос при превышении лимита.
"""

from __future__ import annotations

import re

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY_METHODS = ("POST", "PUT", "PATCH", "DELETE")
_DIGITS_RE = re.compile(r"[0-9]+")


class RequestBodyLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int = 1_000_000) -> None:
        self.app = app
        self.max_bytes = int(max_bytes)

    async def _reject(self, scope: Scope, receive: Receive, send: Send, status: int, detail: str) -> None:
        response = JSONResponse({"detail": detail}, status_code=status)
        await response(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        method = str(scope.get("method") or "").upper()
        if not path.startswith("/api/") or method not in MAX_BODY_METHODS:
            await self.app(scope, receive, send)
            return

        length_values: list[str] = []
        for key, value in scope.get("headers") or []:
            if key.decode("latin-1").lower() == "content-length":
                length_values.append(value.decode("latin-1").strip())
        if length_values:
            if len(set(length_values)) != 1 or not _DIGITS_RE.fullmatch(length_values[0]):
                await self._reject(scope, receive, send, 400, "Некорректный Content-Length")
                return
            if int(length_values[0]) > self.max_bytes:
                await self._reject(scope, receive, send, 413, "Слишком большой запрос")
                return

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            chunk = message.get("body") or b""
            if chunk:
                if len(body) + len(chunk) > self.max_bytes:
                    await self._reject(scope, receive, send, 413, "Слишком большой запрос")
                    return
                body.extend(chunk)
            if not message.get("more_body", False):
                break

        body_bytes = bytes(body)
        delivered = False

        async def replay_receive() -> Message:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            return await receive()

        await self.app(scope, replay_receive, send)
