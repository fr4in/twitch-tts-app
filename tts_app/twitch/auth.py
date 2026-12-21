"""OAuth Twitch: хранение/обновление токенов и вход через локальный callback.

Повторяет проверенный ход из Twitch AI Moderator: Authorization Code Flow,
временный HTTP-сервер на 127.0.0.1, state-защита, обязательный refresh_token,
автообновление access-токена.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from ..secrets import decrypt_secret, encrypt_secret, is_encrypted

AUTHORIZE_URL = "https://id.twitch.tv/oauth2/authorize"
TOKEN_URL = "https://id.twitch.tv/oauth2/token"
VALIDATE_URL = "https://id.twitch.tv/oauth2/validate"

# user:read:chat — EventSub channel.chat.message, chat:read — IRC-канал для
# настоящего тега first-msg.
REQUIRED_SCOPES = ["user:read:chat", "chat:read"]
REFRESH_MARGIN_SECONDS = 300
OAUTH_WAIT_SECONDS = 300

log = logging.getLogger("tts_app")


class AuthError(RuntimeError):
    pass


class NetworkError(RuntimeError):
    """Twitch недоступен по сети — это не повод сбрасывать авторизацию."""
    pass


class TokenStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    SECRET_FIELDS = ("access_token", "refresh_token")

    def load(self) -> dict[str, Any]:
        try:
            if self.path.exists():
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    needs_migration = False
                    for field in self.SECRET_FIELDS:
                        raw = data.get(field)
                        if isinstance(raw, str) and raw:
                            if not is_encrypted(raw):
                                needs_migration = True
                            data[field] = decrypt_secret(raw)
                    if needs_migration:
                        try:
                            self.save(data)
                        except Exception:
                            pass
                    return data
        except Exception:
            pass
        return {}

    def save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = dict(data)
        for field in self.SECRET_FIELDS:
            if payload.get(field):
                payload[field] = encrypt_secret(str(payload[field]))
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.path)

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def info(self) -> dict[str, Any]:
        data = self.load()
        scopes = list(data.get("scopes") or [])
        has_refresh = bool(data.get("refresh_token"))
        has_access = bool(data.get("access_token"))
        scopes_ok = all(scope in scopes for scope in REQUIRED_SCOPES)
        return {
            "authorized": bool(has_access and has_refresh and scopes_ok),
            "login": data.get("login") or "",
            "user_id": data.get("user_id") or "",
            "scopes": scopes,
            "required_scopes": list(REQUIRED_SCOPES),
            # Лишние права бывают только у токена, скопированного из другого
            # приложения (например, Twitch AI Moderator): сам TTS просит
            # исключительно REQUIRED_SCOPES.
            "extra_scopes": [scope for scope in scopes if scope not in REQUIRED_SCOPES],
            "expires_at": data.get("expires_at"),
        }


class TokenManager:
    def __init__(
        self,
        store: TokenStore,
        client_id: str,
        client_secret: str,
        timeout: float = 15.0,
    ):
        self.store = store
        self.client_id = client_id or ""
        self.client_secret = client_secret or ""
        self.timeout = timeout
        self._lock = asyncio.Lock()
        self._validated_token = ""
        self._validated_at = 0.0
        self._validation_ttl = 60.0

    def _require_app(self) -> None:
        if not self.client_id or not self.client_secret:
            raise AuthError("Не заданы Client ID и Client Secret приложения Twitch в настройках.")

    async def _validate(self, access_token: str) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(
                    VALIDATE_URL, headers={"Authorization": f"OAuth {access_token}"}
                )
        except httpx.HTTPError as exc:
            raise NetworkError(f"Twitch недоступен: {exc}") from exc
        if response.status_code == 401:
            raise AuthError("токен Twitch недействителен")
        if response.status_code >= 400:
            raise AuthError(f"Twitch validate {response.status_code}: {response.text[:200]}")
        return response.json()

    @staticmethod
    def _check_scopes(validation: dict[str, Any]) -> None:
        scopes = validation.get("scopes") or []
        missing = [scope for scope in REQUIRED_SCOPES if scope not in scopes]
        if missing:
            raise AuthError(
                "Токену Twitch не хватает прав: " + ", ".join(missing) + ". Пройдите авторизацию заново."
            )

    async def _refresh(self, data: dict[str, Any]) -> dict[str, Any]:
        self._require_app()
        refresh_token = data.get("refresh_token")
        if not refresh_token:
            raise AuthError("Нет refresh_token — пройдите авторизацию Twitch заново.")
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(
                    TOKEN_URL,
                    data={
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                        "grant_type": "refresh_token",
                        "refresh_token": refresh_token,
                    },
                )
        except httpx.HTTPError as exc:
            raise NetworkError(f"Twitch недоступен: {exc}") from exc
        if response.status_code >= 400:
            raise AuthError(
                f"Не удалось обновить токен Twitch ({response.status_code}). Пройдите авторизацию заново."
            )
        token = response.json()
        access_token = token.get("access_token")
        if not access_token:
            raise AuthError("Twitch не вернул access_token при обновлении.")
        validation = await self._validate(access_token)
        self._check_scopes(validation)
        expires_in = token.get("expires_in") or validation.get("expires_in") or 3600
        updated = {
            "access_token": access_token,
            "refresh_token": token.get("refresh_token") or refresh_token,
            "expires_at": time.time() + float(expires_in),
            "user_id": validation.get("user_id") or data.get("user_id") or "",
            "login": validation.get("login") or data.get("login") or "",
            "scopes": validation.get("scopes") or [],
            "updated_at": time.time(),
        }
        self.store.save(updated)
        self._validated_token = access_token
        self._validated_at = time.monotonic()
        log.info("[twitch] токен обновлён (аккаунт %s)", updated["login"] or "?")
        return updated

    async def ensure_valid(self) -> dict[str, Any]:
        # EventSub и IRC делят один TokenManager: сериализуем проверку/refresh,
        # чтобы не крутить refresh-токен дважды одновременно.
        async with self._lock:
            data = self.store.load()
            if not data.get("access_token"):
                raise AuthError("Нет авторизации Twitch — нажмите «Авторизоваться» в панели.")
            self._require_app()
            expires_at = float(data.get("expires_at") or 0)
            if not expires_at or time.time() > expires_at - REFRESH_MARGIN_SECONDS:
                return await self._refresh(data)
            access_token = str(data["access_token"])
            now = time.monotonic()
            if access_token == self._validated_token and now - self._validated_at < self._validation_ttl:
                return data
            try:
                validation = await self._validate(access_token)
            except NetworkError:
                # Сеть может подняться позже (например, сразу после входа в Windows).
                if expires_at and time.time() < expires_at - 30:
                    return data
                raise
            except AuthError as exc:
                if data.get("refresh_token"):
                    return await self._refresh(data)
                raise AuthError("Токен Twitch истёк — пройдите авторизацию заново.") from exc
            self._check_scopes(validation)
            self._validated_token = access_token
            self._validated_at = time.monotonic()
            updated = dict(data)
            updated["user_id"] = validation.get("user_id") or data.get("user_id") or ""
            updated["login"] = validation.get("login") or data.get("login") or ""
            updated["scopes"] = validation.get("scopes") or []
            if validation.get("expires_in"):
                updated["expires_at"] = time.time() + float(validation["expires_in"])
            self.store.save(updated)
            return updated

    async def force_refresh(self) -> dict[str, Any]:
        async with self._lock:
            data = self.store.load()
            if not data.get("refresh_token"):
                raise AuthError("Нет refresh_token — пройдите авторизацию Twitch заново.")
            return await self._refresh(data)


def _oauth_page(title: str, body: str) -> str:
    return (
        "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
        f"<title>{title}</title><style>"
        "body{font:16px/1.5 system-ui,'Segoe UI',sans-serif;margin:0;display:grid;place-items:center;"
        "min-height:100vh;background:#0e0e10;color:#efeff1}"
        "main{max-width:34rem;padding:2rem;background:#18181b;border:1px solid #2a2a30;border-radius:14px}"
        "h1{margin:0 0 .75rem;font-size:1.3rem}p{margin:.35rem 0;color:#c9c9d1}"
        "pre{text-align:left;background:#111114;padding:1rem;border-radius:8px;white-space:pre-wrap}"
        "</style></head><body><main>" + body + "</main></body></html>"
    )


class OAuthFlow:
    def __init__(
        self,
        store: TokenStore,
        client_id: str,
        client_secret: str,
        port: int = 3001,
        on_finished: Callable[[dict[str, Any]], Any] | None = None,
        log_fn: Callable[[str], None] | None = None,
    ):
        self.store = store
        self.client_id = client_id or ""
        self.client_secret = client_secret or ""
        self.port = int(port)
        self.on_finished = on_finished
        self._log = log_fn or (lambda message: log.info("[oauth] %s", message))
        self.status: dict[str, Any] = {"state": "idle", "message": "", "url": "", "login": ""}
        self._server: asyncio.AbstractServer | None = None
        self._timer_task: asyncio.Task | None = None
        self._state: str = ""
        self._exchanging = False
        self._finished = False

    @property
    def redirect_uri(self) -> str:
        return f"http://localhost:{self.port}/callback"

    def status_dict(self) -> dict[str, Any]:
        return dict(self.status)

    async def start(self) -> str:
        if not self.client_id or not self.client_secret:
            raise ValueError("Не заданы Client ID и Client Secret приложения Twitch в настройках.")
        await self._stop_listener()
        self._state = secrets.token_urlsafe(32)
        self._exchanging = False
        self._finished = False
        params = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": " ".join(REQUIRED_SCOPES),
            "state": self._state,
            "force_verify": "true",
        }
        url = f"{AUTHORIZE_URL}?{urlencode(params)}"
        try:
            self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", self.port)
        except OSError as exc:
            raise ValueError(
                f"Порт {self.port} занят (возможно, уже идёт авторизация). Укажите другой порт в настройках "
                f"и добавьте Redirect URL http://localhost:<порт>/callback в приложении Twitch."
            ) from exc
        self.status = {
            "state": "waiting",
            "message": "Подтвердите доступ в открывшейся вкладке Twitch.",
            "url": url,
            "login": "",
        }
        self._timer_task = asyncio.create_task(self._timeout())
        return url

    async def _timeout(self) -> None:
        try:
            await asyncio.sleep(OAUTH_WAIT_SECONDS)
        except asyncio.CancelledError:
            return
        if self.status.get("state") == "waiting":
            await self._finish(state="failed", message="Не дождались возвращения из Twitch. Попробуйте ещё раз.")

    async def _stop_listener(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
            try:
                await server.wait_closed()
            except Exception:
                pass
        task, self._timer_task = self._timer_task, None
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    async def _finish(self, **changes: Any) -> None:
        self._finished = True
        self.status = {**self.status, **changes, "url": ""}
        snapshot = dict(self.status)
        await self._stop_listener()
        callback = self.on_finished
        if callback is not None:
            try:
                result = callback(snapshot)
                if inspect.isawaitable(result):
                    asyncio.create_task(result)
            except Exception as exc:  # noqa: BLE001
                log.warning("[oauth] on_finished error: %s", exc)

    async def stop(self) -> None:
        if not self._finished:
            self.status = {"state": "idle", "message": "", "url": "", "login": ""}
        self._finished = True
        await self._stop_listener()

    async def _respond(
        self,
        writer: asyncio.StreamWriter,
        status_code: int,
        title: str,
        body_html: str,
    ) -> None:
        body = _oauth_page(title, body_html).encode("utf-8")
        reason = {200: "OK", 400: "Bad Request", 404: "Not Found", 500: "Internal Server Error"}.get(
            status_code, "OK"
        )
        headers = (
            f"HTTP/1.1 {status_code} {reason}\r\n"
            "Content-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        try:
            writer.write(headers + body)
            await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=10)
        except Exception:
            try:
                writer.close()
            except Exception:
                pass
            return
        # Дочитываем заголовки, чтобы браузер не получил reset.
        try:
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=5)
                if not line or line in (b"\r\n", b"\n"):
                    break
        except Exception:
            pass

        try:
            parts = request_line.decode("utf-8", errors="replace").split(" ")
            target = parts[1] if len(parts) >= 2 else "/"
            parsed = urlparse(target)
            query = parse_qs(parsed.query)
            if parsed.path != "/callback":
                await self._respond(writer, 404, "Не найдено", "<h1>Не найдено</h1>")
                return
            if self._finished:
                await self._respond(
                    writer, 200, "Twitch OAuth",
                    "<h1>Авторизация уже завершена</h1><p>Токен сохранён. Эту вкладку можно закрыть.</p>",
                )
                return
            if self._exchanging:
                await self._respond(
                    writer, 200, "Twitch OAuth",
                    "<h1>Обработка…</h1><p>Подождите секунду.</p>",
                )
                return
            if (query.get("state") or [""])[0] != self._state:
                await self._respond(
                    writer, 400, "Ошибка", "<h1>Чужой ответ</h1><p>state не совпал.</p>"
                )
                return
            denied = (query.get("error") or [""])[0]
            if denied:
                description = (query.get("error_description") or [denied])[0]
                await self._respond(
                    writer, 400, "Отказано",
                    f"<h1>Twitch отказал</h1><p>{description}</p>",
                )
                await self._finish(state="failed", message=description)
                return
            code = (query.get("code") or [""])[0]
            if not code:
                await self._respond(writer, 400, "Ошибка", "<h1>Нет кода авторизации</h1>")
                return

            self._exchanging = True
            try:
                token = await self._exchange_code(code)
                if not token.get("refresh_token"):
                    message = (
                        "Twitch не вернул refresh_token — обновлять токен будет нечем. "
                        "Проверьте, что у приложения на dev.twitch.tv есть Client Secret."
                    )
                    await self._respond(
                        writer, 400, "Неполный токен",
                        f"<h1>Неполный токен</h1><p>{message}</p>",
                    )
                    await self._finish(state="failed", message=message)
                    return
                validation = await self._validate_token(token["access_token"])
                missing = [
                    scope for scope in REQUIRED_SCOPES if scope not in (validation.get("scopes") or [])
                ]
                if missing:
                    message = "Не выданы обязательные права: " + ", ".join(missing)
                    await self._respond(
                        writer, 400, "Мало прав", f"<h1>Мало прав</h1><p>{message}</p>"
                    )
                    await self._finish(state="failed", message=message)
                    return
                expires_in = token.get("expires_in") or validation.get("expires_in") or 3600
                self.store.save(
                    {
                        "access_token": token["access_token"],
                        "refresh_token": token["refresh_token"],
                        "expires_at": time.time() + float(expires_in),
                        "user_id": validation.get("user_id") or "",
                        "login": validation.get("login") or "",
                        "scopes": validation.get("scopes") or [],
                        "updated_at": time.time(),
                    }
                )
                login = validation.get("login") or ""
                scopes_count = len(validation.get("scopes") or [])
                await self._respond(
                    writer, 200, "Готово",
                    "<h1>Авторизация пройдена</h1>"
                    f"<p>Аккаунт: <b>{login}</b>, прав выдано: {scopes_count}.</p>"
                    "<p>Эту вкладку можно закрыть и вернуться на панель.</p>",
                )
                self._log(f"авторизация пройдена: {login}")
                await self._finish(state="done", message="Авторизация пройдена.", login=login)
            except Exception as exc:  # noqa: BLE001
                await self._respond(
                    writer, 500, "Ошибка",
                    f"<h1>Ошибка авторизации</h1><pre>{exc}</pre>",
                )
                await self._finish(state="failed", message=str(exc))
            finally:
                self._exchanging = False
        except Exception as exc:  # noqa: BLE001
            log.warning("[oauth] ошибка обработки callback: %s", exc)
            try:
                await self._respond(writer, 500, "Ошибка", "<h1>Внутренняя ошибка</h1>")
            except Exception:
                pass

    async def _exchange_code(self, code: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                TOKEN_URL,
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": self.redirect_uri,
                },
            )
        if response.status_code >= 400:
            raise RuntimeError(f"Twitch OAuth {response.status_code}: {response.text[:300]}")
        return response.json()

    async def _validate_token(self, access_token: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(
                VALIDATE_URL, headers={"Authorization": f"OAuth {access_token}"}
            )
        if response.status_code >= 400:
            raise RuntimeError(f"Twitch validate {response.status_code}: {response.text[:300]}")
        return response.json()
