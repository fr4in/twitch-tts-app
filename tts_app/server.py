"""HTTP-сервер приложения: REST API, SSE, overlay и статика панели."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import threading
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from . import __version__, paths
from .body_limit import RequestBodyLimitMiddleware
from .config import public_config_dict
from .service import TTSService
from .tts.audio import resolve_output_device
from .tts.providers.base import ProviderError
from .twitch.auth import AuthError, NetworkError, is_safe_verification_uri
from .twitch.eventsub import HelixError, build_custom_reward_payload
from .users import VALID_LEVELS

log = logging.getLogger("tts_app")

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}
SESSION_COOKIE = "tts_session"
MAX_REQUEST_BODY = 1_000_000
CSP_PANEL = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; img-src 'self' data:; media-src 'self' blob:; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
)
CSP_OVERLAY = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; img-src 'self' data:; media-src 'self' blob:; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
)


def _sse(event_type: str, data: Any) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event_type}\ndata: {payload}\n\n"


def _safe_errors(exc: ValidationError) -> list[dict[str, Any]]:
    """Ошибки валидации без введённых значений (там могут быть секреты)."""
    return [
        item
        for item in exc.errors(include_url=False, include_context=False, include_input=False)
    ]


def _is_channel_owner_mismatch_text(text: str) -> bool:
    low = str(text or "").lower()
    return (
        "must match the user id found in the request" in low
        or (
            "broadcaster_id" in low
            and ("oauth token" in low or "must match" in low or "user id" in low)
        )
    )


def _reward_action_error(exc: HelixError) -> tuple[int, str]:
    """Понятный текст ошибки Helix для создания/удаления награды."""
    text = str(exc).lower()
    code = int(exc.status_code or 0)
    if code in (400, 401, 403, 404) and _is_channel_owner_mismatch_text(text):
        return (
            400,
            "Награды Channel Points доступны только под аккаунтом канала — "
            "текущий вход выполнен под другим аккаунтом Twitch. Войдите под аккаунтом стримера "
            "или выберите свой канал.",
        )
    if code == 401:
        if any(token in text for token in ("scope", "permission", "manage:redemptions")):
            return (
                403,
                "Не хватает права channel:manage:redemptions — разрешите управление наградами.",
            )
        return 401, "Токен Twitch недействителен — войдите с Twitch заново."
    if code == 403:
        if any(token in text for token in ("scope", "permission", "manage:redemptions")):
            return (
                403,
                "Не хватает права channel:manage:redemptions — разрешите управление наградами.",
            )
        if any(token in text for token in ("maximum", "limit", "too many", " 50")):
            return (
                400,
                "Достигнут лимит 50 наград на канале — удалите лишнюю награду в Twitch.",
            )
        return 403, "Награды Channel Points доступны только компаньонам и партнёрам Twitch."
    if code == 400:
        title_conflict = "title" in text and any(
            token in text
            for token in ("already", "exist", "unique", "duplicate", "in use", "taken", "same")
        )
        if title_conflict or any(
            token in text for token in ("same title", "already exists", "duplicate", "same name")
        ):
            return 400, "Награда с таким названием уже существует — выберите другое название."
        if any(token in text for token in ("maximum", "limit", "too many", " 50")):
            return (
                400,
                "Достигнут лимит 50 наград на канале — удалите лишнюю награду в Twitch.",
            )
        return 400, "Twitch отклонил запрос награды — проверьте название, цену и подсказку."
    if code == 404:
        return 404, "Награда не найдена в Twitch — возможно, она уже удалена. Обновите список."
    if code == 0:
        return 502, "Twitch недоступен — проверьте соединение и попробуйте ещё раз."
    return 502, "Не удалось выполнить действие с наградой в Twitch."


class TestVoiceBody(BaseModel):
    voice: str
    text: str = "Привет! Это проверка голоса."
    bypass_processing: bool = False


class UserBody(BaseModel):
    nick: str
    level: str = "whitelist"
    voice: str | None = None
    speak_nick: bool = False
    no_command: bool = False
    blocked: bool = False


class AuthStartBody(BaseModel):
    groups: list[str] = Field(default_factory=list)


class ChannelPointRewardBody(BaseModel):
    title: str
    cost: int
    prompt: str = ""
    background_color: str = "#9146ff"
    global_cooldown_seconds: int = 0


class AutostartBody(BaseModel):
    enabled: bool


class OverlayPlayedBody(BaseModel):
    job_id: str = Field(min_length=1, max_length=128)


class OverlayStartedBody(BaseModel):
    job_id: str = Field(min_length=1, max_length=128)


class AudioStateBody(BaseModel):
    volume: int | None = Field(default=None, ge=0, le=100)
    muted: bool | None = None


class ProviderPatchBody(BaseModel):
    enabled: bool | None = None
    api_key: str | None = None
    model: str | None = None
    region: str | None = None
    language: str | None = None
    folder_id: str | None = None
    base_url: str | None = None
    voice: str | None = None
    monthly_char_limit: int | None = None


class FallbackBody(BaseModel):
    to_local: bool | None = None
    voice: str | None = None


class CacheBody(BaseModel):
    enabled: bool | None = None


class FishVoiceBody(BaseModel):
    name: str
    voice_id: str


class FishVoicePatchBody(BaseModel):
    speed: float | None = None
    volume: float | None = None
    latency: str | None = None


def create_app(service: TTSService | None = None) -> FastAPI:
    svc = service or TTSService()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await svc.startup()
        try:
            yield
        finally:
            await svc.shutdown()

    app = FastAPI(
        title="Twitch TTS",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.service = svc
    app.add_middleware(RequestBodyLimitMiddleware, max_bytes=MAX_REQUEST_BODY)

    def _with_session_cookie(response: Response) -> Response:
        response.set_cookie(
            key=SESSION_COOKIE,
            value=svc.api_token,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return response

    @app.middleware("http")
    async def local_guard(request: Request, call_next):
        path = request.url.path
        if path.startswith("/api/"):
            supplied = (
                request.headers.get("x-tts-token")
                or request.cookies.get(SESSION_COOKIE)
                or ""
            )
            if not supplied or not hmac.compare_digest(supplied, svc.api_token):
                return JSONResponse({"detail": "Не авторизовано"}, status_code=401)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
        )
        content_type = response.headers.get("content-type", "")
        if content_type.startswith("text/html"):
            csp = CSP_OVERLAY if path.startswith("/overlay") else CSP_PANEL
            response.headers.setdefault("Content-Security-Policy", csp)
        return response

    # ---------------------------------------------------------------- status / control

    @app.get("/api/status")
    async def api_status() -> dict[str, Any]:
        return svc.get_status()

    @app.get("/api/updates")
    async def api_updates() -> dict[str, Any]:
        return svc.get_update_status()

    @app.post("/api/updates/check")
    async def api_updates_check() -> dict[str, Any]:
        return svc.check_updates()

    @app.post("/api/updates/dismiss")
    async def api_updates_dismiss() -> dict[str, Any]:
        return svc.dismiss_update_prompt()

    @app.post("/api/updates/download")
    async def api_updates_download() -> dict[str, Any]:
        try:
            return svc.download_update()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/updates/install")
    async def api_updates_install() -> dict[str, Any]:
        try:
            return svc.install_update()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/jobs")
    async def api_jobs() -> dict[str, Any]:
        return {"jobs": svc.jobs_snapshot()}

    @app.post("/api/bot/start")
    async def api_bot_start() -> dict[str, Any]:
        try:
            await svc.start_bot()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return svc.get_status()

    @app.post("/api/bot/stop")
    async def api_bot_stop() -> dict[str, Any]:
        await svc.stop_bot()
        return svc.get_status()

    @app.post("/api/skip")
    async def api_skip() -> dict[str, Any]:
        svc.skip()
        return {"ok": True}

    @app.post("/api/audio/state")
    async def api_audio_state(body: AudioStateBody) -> dict[str, Any]:
        return svc.set_audio_state(volume=body.volume, muted=body.muted)

    @app.get("/api/logs")
    async def api_logs(limit: int = 300) -> dict[str, Any]:
        return {"logs": svc.ring_log.snapshot(max(1, min(limit, 500)))}

    @app.post("/api/window/show")
    async def api_window_show() -> Any:
        """Показать окно уже запущенного приложения (второй запуск exe, клик по трею)."""
        callback = svc.on_show_window
        if not callable(callback):
            return JSONResponse(
                {"ok": False, "detail": "окно приложения недоступно (запущено без окна)"},
                status_code=503,
            )
        try:
            shown = await asyncio.to_thread(callback)
        except Exception as exc:  # noqa: BLE001
            log.warning("[окно] не удалось показать окно: %s", exc)
            return JSONResponse(
                {"ok": False, "detail": "не удалось показать окно"}, status_code=503
            )
        if not shown:
            return JSONResponse({"ok": False, "detail": "не удалось показать окно"}, status_code=503)
        return {"ok": True}

    # ---------------------------------------------------------------- config

    @app.get("/api/config")
    async def api_config_get() -> dict[str, Any]:
        return public_config_dict(svc.store.get())

    @app.patch("/api/config")
    async def api_config_patch(patch: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            cfg = await svc.apply_config(patch)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=_safe_errors(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return public_config_dict(cfg)

    # ---------------------------------------------------------------- voices / audio

    @app.get("/api/voices")
    async def api_voices() -> dict[str, Any]:
        cfg = svc.store.get()
        return {
            "default": cfg.default_voice,
            "voices": svc.registry.catalog_list(),
            "models": svc.registry.models_status(),
        }

    @app.post("/api/voices/test")
    async def api_voice_test(body: TestVoiceBody) -> Response:
        try:
            wav = await asyncio.to_thread(
                svc.synthesize_test, body.voice, body.text, bypass_processing=body.bypass_processing
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ProviderError as exc:
            log.warning("[голос] облачный синтез %s не удался: %s", body.voice, exc)
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            log.exception("[голос] ошибка теста %s: %s", body.voice, exc)
            raise HTTPException(
                status_code=500,
                detail="Ошибка синтеза — подробности в логе приложения",
            ) from exc
        return Response(
            content=wav,
            media_type="audio/wav",
            headers={"Cache-Control": "no-store"},
        )

    # ---------------------------------------------------------------- cloud tts providers

    def _provider_or_404(provider_id: str) -> None:
        if provider_id not in svc.registry.providers:
            raise HTTPException(status_code=404, detail=f"Неизвестный TTS-сервис: {provider_id}")

    @app.get("/api/tts/providers")
    async def api_tts_providers() -> dict[str, Any]:
        return svc.providers_snapshot()

    @app.patch("/api/tts/providers/{provider_id}")
    async def api_tts_provider_patch(provider_id: str, body: ProviderPatchBody) -> dict[str, Any]:
        _provider_or_404(provider_id)
        patch = body.model_dump(exclude_unset=True)
        try:
            return await asyncio.to_thread(svc.update_provider, provider_id, patch)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=_safe_errors(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/tts/providers/{provider_id}/check")
    async def api_tts_provider_check(provider_id: str) -> dict[str, Any]:
        _provider_or_404(provider_id)
        return await asyncio.to_thread(svc.check_provider, provider_id)

    @app.post("/api/tts/providers/{provider_id}/refresh-voices")
    async def api_tts_provider_refresh(provider_id: str) -> dict[str, Any]:
        _provider_or_404(provider_id)
        try:
            return await asyncio.to_thread(svc.refresh_provider_voices, provider_id)
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/tts/fallback")
    async def api_tts_fallback_patch(body: FallbackBody) -> dict[str, Any]:
        patch = body.model_dump(exclude_unset=True)
        try:
            return svc.update_fallback(patch)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/tts/cache")
    async def api_tts_cache_patch(body: CacheBody) -> dict[str, Any]:
        patch = body.model_dump(exclude_unset=True)
        try:
            return await asyncio.to_thread(svc.update_cache, patch)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/tts/providers/fish/voices")
    async def api_fish_voice_add(body: FishVoiceBody) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(svc.add_fish_voice, body.name, body.voice_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/tts/providers/fish/voices/{alias}/calibrate")
    async def api_fish_voice_calibrate(alias: str) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(svc.calibrate_fish_voice, alias)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.delete("/api/tts/providers/fish/voices/{alias}")
    async def api_fish_voice_remove(alias: str) -> dict[str, Any]:
        try:
            return svc.remove_fish_voice(alias)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.patch("/api/tts/providers/fish/voices/{alias}")
    async def api_fish_voice_patch(alias: str, body: FishVoicePatchBody) -> dict[str, Any]:
        patch = body.model_dump(exclude_unset=True)
        try:
            return svc.update_fish_voice(alias, patch)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/audio/devices")
    async def api_audio_devices() -> dict[str, Any]:
        cfg = svc.store.get()
        return {
            "devices": await asyncio.to_thread(svc.audio_devices),
            "output": cfg.audio.output,
            "device": cfg.audio.device,
            "resolved_index": resolve_output_device(cfg.audio.device),
        }

    # ---------------------------------------------------------------- users

    @app.get("/api/chatters")
    async def api_chatters(limit: int = 300) -> dict[str, Any]:
        safe_limit = max(1, min(int(limit), 1000))
        return {"chatters": svc.users.list_recent_chatters(safe_limit)}

    @app.get("/api/users")
    async def api_users() -> dict[str, Any]:
        return {"users": [user.to_dict() for user in svc.users.list_users()]}

    @app.post("/api/users")
    async def api_users_upsert(body: UserBody) -> dict[str, Any]:
        level = (body.level or "whitelist").strip().lower()
        if level not in VALID_LEVELS:
            raise HTTPException(status_code=400, detail=f"Неизвестный уровень: {level}")
        voice = None
        if body.voice:
            info = svc.registry.resolve(body.voice)
            if info is None:
                raise HTTPException(status_code=400, detail=f"Голос недоступен: {body.voice}")
            voice = info.alias
        try:
            entry = svc.users.set_user(
                body.nick,
                level=level,
                voice=voice,
                speak_nick=body.speak_nick,
                no_command=body.no_command,
                blocked=body.blocked,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        svc.log.info("[пользователи] сохранён %s (%s)", entry.nick, entry.level)
        svc.publish_users()
        return entry.to_dict()

    @app.delete("/api/users/{nick}")
    async def api_users_delete(nick: str) -> dict[str, Any]:
        removed = svc.users.remove_user(nick)
        if removed:
            svc.log.info("[пользователи] удалён %s", nick.lower())
            svc.publish_users()
        return {"ok": removed}

    # ---------------------------------------------------------------- auth

    @app.get("/api/auth/status")
    async def api_auth_status() -> dict[str, Any]:
        return svc.auth_status()

    @app.post("/api/auth/start")
    async def api_auth_start(body: AuthStartBody | None = Body(default=None)) -> dict[str, Any]:
        try:
            if body is None:
                flow = await svc.start_auth()
            else:
                flow = await svc.start_auth(groups=body.groups)
        except NetworkError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except (ValueError, AuthError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        uri = str(flow.get("verification_uri") or "")
        if uri and is_safe_verification_uri(uri):
            threading.Thread(target=webbrowser.open, args=(uri,), daemon=True).start()
        return {"flow": flow, "status": svc.auth_status()}

    @app.post("/api/auth/cancel")
    async def api_auth_cancel() -> dict[str, Any]:
        return await svc.cancel_auth()

    @app.post("/api/auth/logout")
    async def api_auth_logout() -> dict[str, Any]:
        await svc.logout()
        return svc.auth_status()

    @app.get("/api/channel_points/rewards")
    async def api_channel_point_rewards() -> dict[str, Any]:
        try:
            rewards = await svc.channel_point_rewards()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except HelixError as exc:
            if _is_channel_owner_mismatch_text(str(exc)):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Награды Channel Points доступны только под аккаунтом канала — "
                        "текущий вход выполнен под другим аккаунтом Twitch. Войдите под аккаунтом "
                        "стримера или выберите свой канал. Вход в чат при этом не сбрасывается."
                    ),
                ) from exc
            if exc.status_code == 401:
                raise HTTPException(
                    status_code=401,
                    detail="Токен Twitch недействителен — войдите с Twitch заново.",
                ) from exc
            if exc.status_code == 403:
                raise HTTPException(
                    status_code=403,
                    detail="Награды Channel Points доступны только компаньонам и партнёрам Twitch.",
                ) from exc
            if exc.status_code == 0:
                raise HTTPException(
                    status_code=502,
                    detail="Twitch недоступен — проверьте соединение и попробуйте ещё раз.",
                ) from exc
            raise HTTPException(
                status_code=502,
                detail="Не удалось получить награды Channel Points из Twitch.",
            ) from exc
        except NetworkError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except AuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        return {"rewards": rewards}

    @app.post("/api/channel_points/rewards")
    async def api_channel_point_rewards_create(
        body: ChannelPointRewardBody,
    ) -> dict[str, Any]:
        fields = body.model_dump()
        try:
            # Валидация полей до обращения к Twitch (422 вместо 400 от Helix).
            build_custom_reward_payload(
                title=fields["title"],
                cost=fields["cost"],
                prompt=fields["prompt"],
                background_color=fields["background_color"],
                global_cooldown_seconds=fields["global_cooldown_seconds"],
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            return await svc.create_channel_point_reward(fields)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except NetworkError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except AuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except HelixError as exc:
            status_code, detail = _reward_action_error(exc)
            raise HTTPException(status_code=status_code, detail=detail) from exc

    @app.delete("/api/channel_points/rewards/{reward_id}")
    async def api_channel_point_rewards_delete(reward_id: str) -> dict[str, Any]:
        try:
            return await svc.delete_channel_point_reward(reward_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except NetworkError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except AuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except HelixError as exc:
            status_code, detail = _reward_action_error(exc)
            raise HTTPException(status_code=status_code, detail=detail) from exc

    # ---------------------------------------------------------------- autostart

    @app.get("/api/autostart")
    async def api_autostart_get() -> dict[str, Any]:
        from .autostart import autostart_status

        return autostart_status()

    @app.post("/api/autostart")
    async def api_autostart_set(body: AutostartBody) -> dict[str, Any]:
        from .autostart import set_autostart

        ok, message = set_autostart(body.enabled)
        if not ok:
            raise HTTPException(status_code=400, detail=message)
        svc.log.info("[автозапуск] %s", message)
        from .autostart import autostart_status

        return autostart_status()

    # ---------------------------------------------------------------- SSE

    @app.get("/api/events")
    async def api_events(request: Request) -> StreamingResponse:
        queue = svc.bus.subscribe()

        async def generator():
            try:
                yield _sse("status", svc.get_status())
                yield _sse("jobs", svc.jobs_snapshot())
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=12.0)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    yield _sse(event["type"], event["data"])
            except asyncio.CancelledError:
                pass
            finally:
                svc.bus.unsubscribe(queue)

        return StreamingResponse(generator(), media_type="text/event-stream", headers=SSE_HEADERS)

    # ---------------------------------------------------------------- overlay

    @app.get("/dock")
    async def dock_page() -> Response:
        dock_file = paths.WEB_DIST_DIR / "dock.html"
        if dock_file.is_file():
            return _with_session_cookie(
                FileResponse(
                    dock_file,
                    media_type="text/html; charset=utf-8",
                    headers={"Cache-Control": "no-store, max-age=0"},
                )
            )
        return _with_session_cookie(
            HTMLResponse(
                "<!doctype html><html lang='ru'><meta charset='utf-8'>"
                "<title>Twitch TTS — док-панель</title>"
                "<body style='font:15px system-ui;background:#0e0e10;color:#efeff1;padding:1.5rem'>"
                "<h1>Док-панель ещё не собрана</h1>"
                "<p>Выполните <code>npm install &amp;&amp; npm run build</code> в папке "
                "<code>frontend</code> (или запустите <code>build.ps1</code>).</p></body></html>",
                status_code=200,
                headers={"Cache-Control": "no-store, max-age=0"},
            )
        )

    @app.get("/overlay")
    async def overlay_page() -> Response:
        overlay_file = paths.OVERLAY_FILE
        if not overlay_file.is_file():
            raise HTTPException(status_code=404, detail="overlay/index.html не найден")
        return _with_session_cookie(FileResponse(overlay_file, media_type="text/html; charset=utf-8"))

    @app.get("/api/overlay/events")
    async def overlay_events(request: Request) -> StreamingResponse:
        queue = svc.bus.subscribe()

        async def generator():
            try:
                yield "retry: 1500\n\n"
                yield _sse("overlay_volume", svc.audio_state())
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=12.0)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    if event["type"] not in ("overlay_play", "overlay_skip", "overlay_volume"):
                        continue
                    yield _sse(event["type"], event["data"])
            except asyncio.CancelledError:
                pass
            finally:
                svc.bus.unsubscribe(queue)

        return StreamingResponse(generator(), media_type="text/event-stream", headers=SSE_HEADERS)

    @app.get("/api/overlay/audio/{job_id}")
    async def overlay_audio(job_id: str) -> Response:
        wav = svc.get_overlay_audio(job_id)
        if wav is None:
            raise HTTPException(status_code=404, detail="аудио не найдено")
        return Response(
            content=wav,
            media_type="audio/wav",
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/overlay/started")
    async def overlay_started(body: OverlayStartedBody) -> dict[str, Any]:
        svc.overlay_started(body.job_id)
        return {"ok": True}

    @app.post("/api/overlay/played")
    async def overlay_played(body: OverlayPlayedBody) -> dict[str, Any]:
        svc.overlay_played(body.job_id)
        return {"ok": True}

    # ---------------------------------------------------------------- static panel

    web_dist = paths.WEB_DIST_DIR
    assets_dir = web_dist / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    def _index_response() -> Response:
        index_file = web_dist / "index.html"
        if index_file.is_file():
            return _with_session_cookie(
                FileResponse(
                    index_file,
                    media_type="text/html; charset=utf-8",
                    headers={"Cache-Control": "no-store, max-age=0"},
                )
            )
        return _with_session_cookie(
            HTMLResponse(
                "<!doctype html><html lang='ru'><meta charset='utf-8'><title>Twitch TTS</title>"
                "<body style='font:16px system-ui;background:#0e0e10;color:#efeff1;padding:2rem'>"
                "<h1>Панель ещё не собрана</h1>"
                "<p>Выполните <code>npm install &amp;&amp; npm run build</code> в папке <code>frontend</code> "
                "(или запустите <code>build.ps1</code>).</p></body></html>",
                status_code=200,
                headers={"Cache-Control": "no-store, max-age=0"},
            )
        )

    @app.get("/")
    async def index() -> Response:
        return _index_response()

    @app.get("/{full_path:path}")
    async def spa_fallback(full_path: str) -> Response:
        if full_path.startswith("api/") or full_path.startswith("assets/"):
            raise HTTPException(status_code=404, detail="Not Found")
        if full_path in ("docs", "redoc", "openapi.json") or full_path.startswith(("docs/", "redoc/")):
            raise HTTPException(status_code=404, detail="Not Found")
        if "." in Path(full_path).name and full_path not in ("", "index.html"):
            raise HTTPException(status_code=404, detail="Not Found")
        return _index_response()

    return app
