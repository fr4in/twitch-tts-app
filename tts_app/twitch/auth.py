"""OAuth Twitch: Device Code Flow, хранение/обновление токенов.

Вход устроен без Redirect URL и локального callback-сервера: приложение
запрашивает код устройства, показывает пользователю код и ссылку
``twitch.tv/activate`` и опрашивает токен-эндпоинт до подтверждения.

Поддерживаются оба типа приложений Twitch:
- публичный клиент (Client ID без Client Secret) — режим по умолчанию;
- конфиденциальный клиент (Client ID + Client Secret) — если секрет задан,
  он передаётся при обмене device_code и обновлении refresh-токена.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from ..file_recovery import backup_broken_file
from ..secrets import decrypt_secret, encrypt_secret, is_encrypted, mask_secrets

DEVICE_URL = "https://id.twitch.tv/oauth2/device"
TOKEN_URL = "https://id.twitch.tv/oauth2/token"
VALIDATE_URL = "https://id.twitch.tv/oauth2/validate"
DEVICE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"

# user:read:chat — EventSub channel.chat.message, chat:read — IRC-канал для
# настоящего тега first-msg. Эти права обязательны для любого токена.
REQUIRED_SCOPES = ["user:read:chat", "chat:read"]
# Опциональные группы запрашиваются только при необходимости. Старый токен
# без них остаётся полностью рабочим для чата.
OPTIONAL_SCOPE_GROUPS: dict[str, tuple[str, ...]] = {
    "channel_points": ("channel:read:redemptions", "channel:manage:redemptions"),
}
SCOPE_GROUPS: dict[str, tuple[str, ...]] = {
    "chat": tuple(REQUIRED_SCOPES),
    **OPTIONAL_SCOPE_GROUPS,
}
KNOWN_SCOPES = frozenset(scope for group in SCOPE_GROUPS.values() for scope in group)
SCOPES_VALUE = " ".join(REQUIRED_SCOPES)
REFRESH_MARGIN_SECONDS = 300
DEVICE_DEFAULT_INTERVAL = 5.0
DEVICE_DEFAULT_EXPIRES = 1800.0
SLOW_DOWN_STEP = 5.0
DEVICE_IDLE_STATUS: dict[str, Any] = {
    "state": "idle",
    "message": "",
    "user_code": "",
    "verification_uri": "",
    "login": "",
    "mode": "public",
}

log = logging.getLogger("tts_app")


class AuthError(RuntimeError):
    pass


class NetworkError(RuntimeError):
    """Twitch недоступен по сети — это не повод сбрасывать авторизацию."""
    pass


def normalize_scope_groups(groups: Iterable[str] | None) -> list[str]:
    """Проверить и нормализовать список групп скоупов."""
    out: list[str] = []
    for raw in groups or ():
        name = str(raw or "").strip().lower()
        if not name:
            continue
        if name not in SCOPE_GROUPS:
            raise ValueError(f"Неизвестная группа прав Twitch: {name}")
        if name not in out:
            out.append(name)
    return out


def requested_scopes(groups: Iterable[str] | None = None) -> list[str]:
    """Базовые скоупы + скоупы запрошенных опциональных групп."""
    scopes = list(REQUIRED_SCOPES)
    for group in normalize_scope_groups(groups or ()):
        for scope in SCOPE_GROUPS[group]:
            if scope not in scopes:
                scopes.append(scope)
    return scopes


def _check_validation_claims(
    validation: dict[str, Any],
    *,
    client_id: str,
    mismatch_message: str,
    scopes_prefix: str,
    scopes_suffix: str = "",
    require_client_id: bool = False,
    required_scopes: Iterable[str] | None = None,
) -> None:
    token_client_id = str(validation.get("client_id") or "")
    if (require_client_id or client_id) and token_client_id != client_id:
        raise AuthError(mismatch_message)
    scopes = validation.get("scopes") or []
    expected = list(REQUIRED_SCOPES if required_scopes is None else required_scopes)
    missing = [scope for scope in expected if scope not in scopes]
    if missing:
        raise AuthError(scopes_prefix + ", ".join(missing) + scopes_suffix)


def _oauth_error_text(response: httpx.Response) -> str:
    """Достать код/сообщение ошибки Twitch, не логируя тело целиком."""
    try:
        payload = response.json()
    except Exception:
        payload = None
    if isinstance(payload, dict):
        for key in ("message", "error", "error_description"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    text = (response.text or "").strip()
    return text[:160]


def _parse_token_error(response: httpx.Response) -> tuple[str, str]:
    raw = _oauth_error_text(response)
    code = raw.lower()
    return code, mask_secrets(raw)[:200]


def _is_client_config_error(code: str) -> bool:
    return any(
        token in code
        for token in ("invalid_client", "invalid client", "client secret", "client_secret", "client_id")
    )


def _is_auth_refresh_error(code: str) -> bool:
    return any(
        token in code
        for token in ("invalid_grant", "invalid grant", "invalid refresh", "refresh token", "revoked")
    )


async def _request_token_validation(
    client_factory: Callable[[], httpx.AsyncClient],
    access_token: str,
) -> dict[str, Any]:
    """Запросить /validate; сеть/429/5xx — временная ошибка, не сброс авторизации."""
    try:
        async with client_factory() as client:
            response = await client.get(
                VALIDATE_URL, headers={"Authorization": f"OAuth {access_token}"}
            )
    except httpx.HTTPError as exc:
        raise NetworkError(f"Twitch недоступен: {exc.__class__.__name__}") from exc
    if response.status_code in (408, 429) or response.status_code >= 500:
        raise NetworkError(f"Twitch временно недоступен ({response.status_code})")
    if response.status_code == 401:
        raise AuthError("токен Twitch недействителен")
    if response.status_code >= 400:
        raise AuthError(f"Twitch validate {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise AuthError("Twitch validate вернул некорректный ответ") from exc
    if not isinstance(payload, dict):
        raise AuthError("Twitch validate вернул некорректный ответ")
    return payload


def is_safe_verification_uri(uri: str) -> bool:
    """Разрешить открытие только HTTPS-ссылки Twitch (Device Code Flow)."""
    try:
        parsed = urlparse(str(uri or "").strip())
        port = parsed.port
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return (
        parsed.scheme == "https"
        and host in ("twitch.tv", "www.twitch.tv")
        and not parsed.username
        and not parsed.password
        and port in (None, 443)
    )


class TokenStore:
    SECRET_FIELDS = ("access_token", "refresh_token")

    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            backup = backup_broken_file(self.path)
            log.warning(
                "[twitch] не удалось прочитать %s (%s)%s — авторизация считается отсутствующей",
                self.path.name,
                exc.__class__.__name__,
                f", копия: {backup.name}" if backup else "",
            )
            return {}
        if not isinstance(data, dict):
            backup = backup_broken_file(self.path)
            log.warning(
                "[twitch] файл %s имеет неверный формат%s — авторизация считается отсутствующей",
                self.path.name,
                f", копия: {backup.name}" if backup else "",
            )
            return {}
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
            except Exception as exc:
                log.warning("[twitch] не удалось перешифровать токены: %s", exc.__class__.__name__)
        return data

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

    def info(self, expected_client_id: str | None = None) -> dict[str, Any]:
        data = self.load()
        scopes = [str(scope) for scope in (data.get("scopes") or []) if str(scope)]
        scopes_set = set(scopes)
        has_refresh = bool(data.get("refresh_token"))
        has_access = bool(data.get("access_token"))
        stored_client_id = str(data.get("client_id") or "").strip()
        expected = str(expected_client_id or "").strip()
        client_ok = not expected or stored_client_id == expected
        client_mismatch = bool(expected and stored_client_id and stored_client_id != expected)
        client_missing = bool(expected and not stored_client_id)
        scope_groups: dict[str, dict[str, Any]] = {}
        for name, group_scopes in SCOPE_GROUPS.items():
            missing = [scope for scope in group_scopes if scope not in scopes_set]
            scope_groups[name] = {
                "scopes": list(group_scopes),
                "missing": missing,
                "granted": not missing,
                "required": name == "chat",
            }
        scopes_ok = bool(scope_groups["chat"]["granted"])
        return {
            "authorized": bool(has_access and has_refresh and scopes_ok and client_ok),
            "login": data.get("login") or "",
            "user_id": data.get("user_id") or "",
            "scopes": scopes,
            "required_scopes": list(REQUIRED_SCOPES),
            "scope_groups": scope_groups,
            # Лишние права бывают только у токена, скопированного из другого
            # приложения (например, Twitch AI Moderator): сам TTS просит только
            # базовые права и включённые пользователем опциональные группы.
            "extra_scopes": [scope for scope in scopes if scope not in KNOWN_SCOPES],
            "expires_at": data.get("expires_at"),
            "refresh_issued_at": data.get("refresh_issued_at"),
            "has_tokens": bool(has_access or has_refresh),
            "client_bound": bool(stored_client_id),
            "client_mismatch": client_mismatch,
            "client_missing": client_missing,
        }


class TokenManager:
    def __init__(
        self,
        store: TokenStore,
        client_id: str,
        client_secret: str = "",
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
        lock: asyncio.Lock | None = None,
    ):
        self.store = store
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        self.timeout = timeout
        self.transport = transport
        # Общий lock для всех TokenManager одного сервиса (бот + фоновое продление):
        # refresh-токен публичного клиента одноразовый, два параллельных refresh недопустимы.
        self._lock = lock or asyncio.Lock()
        self._validated_token = ""
        self._validated_at = 0.0
        self._validation_ttl = 60.0

    def _make_client(self) -> httpx.AsyncClient:
        if self.transport is not None:
            return httpx.AsyncClient(
                timeout=self.timeout, transport=self.transport, trust_env=False
            )
        return httpx.AsyncClient(timeout=self.timeout)

    def _require_app(self) -> None:
        if not self.client_id:
            raise AuthError("Не задан Client ID приложения Twitch в настройках.")

    def _token_form(self) -> dict[str, str]:
        form = {"client_id": self.client_id}
        if self.client_secret:
            form["client_secret"] = self.client_secret
        return form

    async def _validate(self, access_token: str) -> dict[str, Any]:
        return await _request_token_validation(self._make_client, access_token)

    def _check_validation(self, validation: dict[str, Any]) -> None:
        _check_validation_claims(
            validation,
            client_id=self.client_id,
            mismatch_message="Токен Twitch выдан для другого приложения — войдите с Twitch заново.",
            scopes_prefix="Токену Twitch не хватает прав: ",
            scopes_suffix=". Войдите с Twitch заново.",
        )

    async def _refresh(self, data: dict[str, Any]) -> dict[str, Any]:
        self._require_app()
        refresh_token = data.get("refresh_token")
        if not refresh_token:
            raise AuthError("Нет refresh_token — войдите с Twitch заново.")
        form = self._token_form()
        form.update({"grant_type": "refresh_token", "refresh_token": str(refresh_token)})
        try:
            async with self._make_client() as client:
                response = await client.post(TOKEN_URL, data=form)
        except httpx.HTTPError as exc:
            raise NetworkError(f"Twitch недоступен: {exc.__class__.__name__}") from exc
        if response.status_code == 429 or response.status_code >= 500:
            raise NetworkError(f"Twitch временно недоступен ({response.status_code})")
        if response.status_code >= 400:
            code, detail = _parse_token_error(response)
            if _is_client_config_error(code):
                # Ошибка Client ID/Secret не означает, что refresh-токен пользователя
                # испорчен: не стираем сохранённую авторизацию.
                raise AuthError(
                    "Twitch отклонил Client ID или Client Secret — проверьте настройки приложения."
                )
            if response.status_code == 401 or _is_auth_refresh_error(code):
                # Refresh-токен истёк (у публичного клиента — 30 дней без
                # использования), отозван или больше не принимается — очищаем,
                # чтобы панель сразу предложила войти заново.
                self.store.clear()
                raise AuthError("Сессия Twitch истекла или отозвана — войдите с Twitch заново.")
            message = f"Twitch отклонил обновление токена ({response.status_code})"
            if detail:
                message += f": {detail}"
            raise AuthError(message)
        try:
            token = response.json()
        except ValueError as exc:
            raise AuthError("Twitch вернул некорректный ответ при обновлении токена.") from exc
        if not isinstance(token, dict):
            raise AuthError("Twitch вернул некорректный ответ при обновлении токена.")
        access_token = token.get("access_token")
        if not access_token:
            raise AuthError("Twitch не вернул access_token при обновлении.")
        new_refresh = token.get("refresh_token") or refresh_token
        expires_in = token.get("expires_in") or data.get("expires_in") or 3600
        issued_at = time.time()
        # У публичных клиентов refresh-токен одноразовый: сохраняем новый сразу,
        # чтобы сбой /validate или сети не потерял ротацию.
        pending = {
            "access_token": str(access_token),
            "refresh_token": str(new_refresh),
            "expires_at": issued_at + float(expires_in),
            "user_id": data.get("user_id") or "",
            "login": data.get("login") or "",
            "scopes": list(data.get("scopes") or []),
            "client_id": self.client_id,
            "refresh_issued_at": issued_at,
            "updated_at": issued_at,
        }
        self.store.save(pending)
        try:
            validation = await self._validate(str(access_token))
            self._check_validation(validation)
        except AuthError:
            # Токен не подошёл (нет прав / чужой client_id / недействителен):
            # не оставляем в хранилище запись, по которой UI считал бы вход живым.
            self.store.clear()
            raise
        expires_in = token.get("expires_in") or validation.get("expires_in") or expires_in
        updated = {
            "access_token": str(access_token),
            "refresh_token": str(new_refresh),
            "expires_at": issued_at + float(expires_in),
            "user_id": validation.get("user_id") or data.get("user_id") or "",
            "login": validation.get("login") or data.get("login") or "",
            "scopes": validation.get("scopes") or [],
            "client_id": self.client_id,
            "refresh_issued_at": issued_at,
            "updated_at": issued_at,
        }
        self.store.save(updated)
        self._validated_token = str(access_token)
        self._validated_at = time.monotonic()
        log.info("[twitch] токен обновлён (аккаунт %s)", updated["login"] or "?")
        return updated

    async def ensure_valid(self) -> dict[str, Any]:
        # EventSub и IRC делят один TokenManager: сериализуем проверку/refresh,
        # чтобы не крутить refresh-токен дважды одновременно.
        async with self._lock:
            data = self.store.load()
            if not data.get("access_token"):
                raise AuthError("Нет авторизации Twitch — войдите с Twitch в панели.")
            self._require_app()
            stored_client_id = str(data.get("client_id") or "").strip()
            if stored_client_id and stored_client_id != self.client_id:
                raise AuthError(
                    "Токен Twitch выдан для другого приложения — войдите с Twitch заново."
                )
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
                raise AuthError("Токен Twitch истёк — войдите с Twitch заново.") from exc
            self._check_validation(validation)
            self._validated_token = access_token
            self._validated_at = time.monotonic()
            updated = dict(data)
            updated["user_id"] = validation.get("user_id") or data.get("user_id") or ""
            updated["login"] = validation.get("login") or data.get("login") or ""
            updated["scopes"] = validation.get("scopes") or []
            updated["client_id"] = self.client_id
            if validation.get("expires_in"):
                updated["expires_at"] = time.time() + float(validation["expires_in"])
            self.store.save(updated)
            return updated

    async def force_refresh(self) -> dict[str, Any]:
        async with self._lock:
            data = self.store.load()
            if not data.get("refresh_token"):
                raise AuthError("Нет refresh_token — войдите с Twitch заново.")
            return await self._refresh(data)

    async def keepalive_if_due(self, max_age_seconds: float) -> dict[str, Any] | None:
        """Обновить токены, если refresh-токен давно не ротировался.

        У публичного клиента Twitch refresh-токен живёт 30 дней, но каждый
        refresh выдаёт новый refresh-токен с новым сроком. Поэтому фоновое
        продление не даёт сессии истечь, пока приложение периодически запущено.
        """
        async with self._lock:
            data = self.store.load()
            if not data.get("access_token") or not data.get("refresh_token"):
                return None
            stored_client_id = str(data.get("client_id") or "").strip()
            if self.client_id and stored_client_id != self.client_id:
                return None
            issued_raw = data.get("refresh_issued_at") or data.get("updated_at")
            try:
                issued_at = float(issued_raw or 0)
            except (TypeError, ValueError):
                issued_at = 0.0
            if issued_at > 0 and time.time() - issued_at < max(0.0, float(max_age_seconds)):
                return None
            return await self._refresh(data)


class DeviceCodeFlow:
    """Вход через Twitch Device Code Flow (без callback-сервера)."""

    def __init__(
        self,
        store: TokenStore,
        client_id: str,
        client_secret: str = "",
        on_finished: Callable[[dict[str, Any]], Any] | None = None,
        log_fn: Callable[[str], None] | None = None,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
        groups: Iterable[str] | None = None,
    ):
        self.store = store
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        self.on_finished = on_finished
        self._log = log_fn or (lambda message: log.info("[oauth] %s", message))
        self.timeout = timeout
        self.transport = transport
        self.groups = normalize_scope_groups(groups)
        self.scopes = requested_scopes(self.groups)
        self.scopes_value = " ".join(self.scopes)
        self.mode = "confidential" if self.client_secret else "public"
        self.status: dict[str, Any] = dict(DEVICE_IDLE_STATUS, mode=self.mode)
        self._poll_task: asyncio.Task | None = None
        self._device_code = ""
        self._interval = DEVICE_DEFAULT_INTERVAL
        self._expires_at = 0.0
        self._finished = False

    def _make_client(self) -> httpx.AsyncClient:
        if self.transport is not None:
            return httpx.AsyncClient(
                timeout=self.timeout, transport=self.transport, trust_env=False
            )
        return httpx.AsyncClient(timeout=self.timeout)

    def _token_form(self) -> dict[str, str]:
        form = {"client_id": self.client_id}
        if self.client_secret:
            form["client_secret"] = self.client_secret
        return form

    def status_dict(self) -> dict[str, Any]:
        return dict(self.status)

    async def start(self) -> dict[str, Any]:
        if not self.client_id:
            raise ValueError("Не задан Client ID приложения Twitch в настройках.")
        await self.stop()
        try:
            async with self._make_client() as client:
                response = await client.post(
                    DEVICE_URL,
                    data={"client_id": self.client_id, "scopes": self.scopes_value},
                )
        except httpx.HTTPError as exc:
            raise NetworkError(f"Twitch недоступен: {exc.__class__.__name__}") from exc
        if response.status_code >= 400:
            _code, detail = _parse_token_error(response)
            message = f"Не удалось начать вход через Twitch ({response.status_code})"
            if detail:
                message += f": {detail}"
            raise AuthError(message)
        try:
            payload = response.json()
        except ValueError as exc:
            raise AuthError("Twitch вернул некорректный ответ при запросе кода.") from exc
        if not isinstance(payload, dict):
            raise AuthError("Twitch вернул некорректный ответ при запросе кода.")
        device_code = str(payload.get("device_code") or "").strip()
        user_code = str(payload.get("user_code") or "").strip()
        verification_uri = str(payload.get("verification_uri") or "").strip()
        if not device_code or not user_code or not verification_uri:
            raise AuthError("Twitch вернул неполный код устройства — попробуйте ещё раз.")
        if not is_safe_verification_uri(verification_uri):
            raise AuthError("Twitch вернул некорректную ссылку для входа — попробуйте ещё раз.")
        try:
            interval = float(payload.get("interval") or DEVICE_DEFAULT_INTERVAL)
            expires_in = float(payload.get("expires_in") or DEVICE_DEFAULT_EXPIRES)
        except (TypeError, ValueError):
            interval = DEVICE_DEFAULT_INTERVAL
            expires_in = DEVICE_DEFAULT_EXPIRES
        self._device_code = device_code
        self._interval = max(0.0, interval)
        self._expires_at = time.monotonic() + max(0.1, expires_in)
        self._finished = False
        self.status = {
            "state": "waiting",
            "message": "Откройте Twitch, подтвердите код и вернитесь в панель.",
            "user_code": user_code,
            "verification_uri": verification_uri,
            "login": "",
            "mode": self.mode,
        }
        self._poll_task = asyncio.create_task(self._poll(), name="twitch-device-poll")
        return self.status_dict()

    async def _stop_task(self) -> None:
        task, self._poll_task = self._poll_task, None
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _finish(self, **changes: Any) -> None:
        self._finished = True
        self._device_code = ""
        self.status = {
            **self.status,
            **changes,
            "user_code": "",
            "verification_uri": "",
        }
        snapshot = dict(self.status)
        await self._stop_task()
        callback = self.on_finished
        if callback is not None:
            try:
                result = callback(snapshot)
                if inspect.isawaitable(result):
                    asyncio.create_task(result)
            except Exception as exc:  # noqa: BLE001
                log.warning("[oauth] on_finished error: %s", exc.__class__.__name__)

    async def stop(self) -> None:
        if not self._finished:
            self.status = dict(DEVICE_IDLE_STATUS, mode=self.mode)
        self._finished = True
        self._device_code = ""
        await self._stop_task()

    async def _poll(self) -> None:
        network_error_logged = False
        try:
            while not self._finished:
                remaining = self._expires_at - time.monotonic()
                if remaining <= 0:
                    await self._finish(
                        state="failed",
                        message="Код подтверждения истёк — нажмите «Войти с Twitch» ещё раз.",
                    )
                    return
                await asyncio.sleep(min(self._interval, remaining))
                if self._finished:
                    return
                if time.monotonic() >= self._expires_at:
                    await self._finish(
                        state="failed",
                        message="Код подтверждения истёк — нажмите «Войти с Twitch» ещё раз.",
                    )
                    return
                try:
                    kind, payload = await self._poll_once()
                except NetworkError:
                    if not network_error_logged:
                        self._log("нет связи с Twitch во время ожидания подтверждения — пробуем снова")
                        network_error_logged = True
                    continue
                network_error_logged = False
                if kind == "pending":
                    continue
                if kind == "slow_down":
                    self._interval += SLOW_DOWN_STEP
                    continue
                if kind == "token":
                    await self._accept_token(payload)
                    return
                if kind == "expired":
                    await self._finish(
                        state="failed",
                        message="Код подтверждения истёк — нажмите «Войти с Twitch» ещё раз.",
                    )
                    return
                if kind == "denied":
                    await self._finish(state="failed", message="Доступ отклонён в Twitch.")
                    return
                await self._finish(
                    state="failed",
                    message=payload or "Не удалось завершить вход через Twitch.",
                )
                return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._log(f"внутренняя ошибка входа: {exc.__class__.__name__}")
            if not self._finished:
                await self._finish(
                    state="failed",
                    message="Не удалось завершить вход через Twitch — попробуйте ещё раз.",
                )

    async def _poll_once(self) -> tuple[str, Any]:
        form = self._token_form()
        form.update(
            {
                "device_code": self._device_code,
                "grant_type": DEVICE_GRANT_TYPE,
                "scopes": self.scopes_value,
            }
        )
        try:
            async with self._make_client() as client:
                response = await client.post(TOKEN_URL, data=form)
        except httpx.HTTPError as exc:
            raise NetworkError(f"Twitch недоступен: {exc.__class__.__name__}") from exc
        if response.status_code == 200:
            try:
                payload = response.json()
            except ValueError:
                return "failed", "Twitch вернул некорректный ответ при входе."
            if not isinstance(payload, dict):
                return "failed", "Twitch вернул некорректный ответ при входе."
            return "token", payload
        if response.status_code in (408, 429) or response.status_code >= 500:
            raise NetworkError(f"Twitch временно недоступен ({response.status_code})")
        code, detail = _parse_token_error(response)
        if "authorization_pending" in code or "pending" == code:
            return "pending", None
        if "slow_down" in code or "slow down" in code:
            return "slow_down", None
        if "access_denied" in code or "denied" in code or "user denied" in code:
            return "denied", None
        if "expired" in code:
            return "expired", None
        if code in ("invalid device code",):
            return "expired", None
        message = f"Не удалось войти через Twitch ({response.status_code})"
        if detail:
            message += f": {detail}"
        return "failed", message

    async def _validate_token(self, access_token: str) -> dict[str, Any]:
        return await _request_token_validation(self._make_client, access_token)

    def _check_validation(self, validation: dict[str, Any]) -> None:
        _check_validation_claims(
            validation,
            client_id=self.client_id,
            mismatch_message="Токен Twitch выдан для другого приложения — войдите заново.",
            scopes_prefix="Не выданы обязательные права: ",
            require_client_id=True,
            required_scopes=self.scopes,
        )

    async def _accept_token(self, token: dict[str, Any]) -> None:
        access_token = str(token.get("access_token") or "")
        refresh_token = str(token.get("refresh_token") or "")
        if not access_token:
            await self._finish(state="failed", message="Twitch не вернул access_token.")
            return
        if not refresh_token:
            await self._finish(
                state="failed",
                message="Twitch не вернул refresh_token — войти и обновлять токен не получится.",
            )
            return
        try:
            validation = await self._validate_token(access_token)
            self._check_validation(validation)
        except AuthError as exc:
            await self._finish(state="failed", message=str(exc))
            return
        except NetworkError:
            await self._finish(
                state="failed",
                message="Не удалось проверить токен Twitch — попробуйте войти ещё раз.",
            )
            return
        expires_in = token.get("expires_in") or validation.get("expires_in") or 3600
        login = str(validation.get("login") or "")
        now = time.time()
        self.store.save(
            {
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_at": now + float(expires_in),
                "user_id": validation.get("user_id") or "",
                "login": login,
                "scopes": validation.get("scopes") or [],
                "client_id": self.client_id,
                "refresh_issued_at": now,
                "updated_at": now,
            }
        )
        self._log(f"авторизация пройдена: {login or '?'} ({self.mode})")
        await self._finish(state="done", message="Авторизация пройдена.", login=login)
