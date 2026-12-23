"""Запуск приложения: сервер, окно WebView2, трей, хоткеи, автозапуск."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import os
import sys
import threading
import time
import webbrowser
from typing import Any

from . import __version__, paths
from .hotkeys import HotkeyManager
from .secrets import read_api_token
from .server import create_app
from .service import TTSService

_SINGLE_HANDLE = None
AUTOSTART_BOT_DELAY = 12.0


def acquire_single_instance() -> bool:
    global _SINGLE_HANDLE
    if os.name != "nt":
        return True
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, "Local\\TwitchTTS_SingleInstance")
    if not handle:
        return True
    _SINGLE_HANDLE = handle
    ERROR_ALREADY_EXISTS = 183
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        try:
            kernel32.CloseHandle(handle)
        except Exception:
            pass
        _SINGLE_HANDLE = None
        return False
    return True


def _read_port_from_config() -> int:
    try:
        data = json.loads(paths.CONFIG_FILE.read_text(encoding="utf-8"))
        port = int(data.get("server_port") or 52741)
        if 1 <= port <= 65535:
            return port
    except Exception:
        pass
    return 52741


def _show_existing_window(port: int, token: str, attempts: int = 3) -> bool:
    """Попросить уже запущенный экземпляр показать своё окно вместо новой вкладки браузера."""
    import httpx

    if not token:
        return False
    url = f"http://127.0.0.1:{port}/api/window/show"
    for attempt in range(attempts):
        try:
            # trust_env=False: системный прокси (WinINET/переменные окружения) не должен
            # перехватывать обращение к локальному серверу 127.0.0.1.
            with httpx.Client(timeout=2.0, trust_env=False) as client:
                response = client.post(url, headers={"X-TTS-Token": token})
            if response.status_code == 200:
                payload = response.json()
                if isinstance(payload, dict) and payload.get("ok"):
                    return True
                return False
            if response.status_code != 503:
                return False
        except Exception:
            return False
        if attempt + 1 < attempts:
            time.sleep(0.25)
    return False


def _show_error(message: str, silent: bool = False) -> None:
    print(f"[Twitch TTS] {message}", file=sys.stderr, flush=True)
    if silent or os.name != "nt":
        return
    try:
        ctypes.windll.user32.MessageBoxW(0, message, "Twitch TTS", 0x10)
    except Exception:
        pass


class ServerThread:
    def __init__(self, app, host: str, port: int) -> None:
        import uvicorn

        self.server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=host,
                port=port,
                log_level="warning",
                access_log=False,
                # Своя конфигурация логирования: в windowed-exe (без консоли)
                # sys.stdout/sys.stderr = None, и dictConfig у uvicorn падает.
                log_config=None,
            )
        )
        self.thread = threading.Thread(target=self._run, name="tts-server", daemon=True)

    def _run(self) -> None:
        try:
            self.server.run()
        except Exception as exc:  # noqa: BLE001
            print(f"[Twitch TTS] ошибка сервера: {exc}", file=sys.stderr, flush=True)

    def start(self, timeout: float = 20.0) -> None:
        self.thread.start()
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.server.started:
                return
            if not self.thread.is_alive():
                break
            time.sleep(0.05)
        if not self.server.started:
            raise RuntimeError(
                "Не удалось запустить локальный сервер. Возможно, порт занят другим приложением."
            )

    def stop(self) -> None:
        try:
            self.server.should_exit = True
        except Exception:
            pass
        if self.thread.is_alive():
            self.thread.join(timeout=6.0)


def _load_tray_image():
    from PIL import Image, ImageDraw

    try:
        if paths.ICON_FILE.is_file():
            with Image.open(paths.ICON_FILE) as image:
                return image.convert("RGBA")
    except Exception:
        pass
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((2, 2, 62, 62), radius=14, fill=(145, 70, 255, 255))
    bars = [(16, 26, 20, 38), (24, 18, 28, 46), (32, 22, 36, 42), (40, 16, 44, 48), (48, 26, 52, 38)]
    for x0, y0, x1, y1 in bars:
        draw.rounded_rectangle((x0, y0, x1, y1), radius=2, fill=(255, 255, 255, 255))
    return image


def _make_tray(on_open, on_skip, on_quit):
    import pystray

    icon = pystray.Icon(
        "TwitchTTS",
        _load_tray_image(),
        "Twitch TTS",
        pystray.Menu(
            pystray.MenuItem("Открыть панель", lambda icon, item: on_open(), default=True),
            pystray.MenuItem("Пропустить", lambda icon, item: on_skip()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Выход", lambda icon, item: on_quit(icon, item)),
        ),
    )
    return icon


def _schedule(service: TTSService, coro_factory) -> None:
    loop = service._loop
    if loop is None or not loop.is_running():
        return
    coro = coro_factory()
    try:
        future = asyncio.run_coroutine_threadsafe(coro, loop)
    except RuntimeError as exc:
        coro.close()
        service.log.warning("[хоткеи] цикл событий уже остановлен: %s", exc)
        return

    def _done(fut):
        try:
            fut.result()
        except Exception as exc:  # noqa: BLE001
            service.log.warning("[хоткеи] действие не выполнено: %s", exc)

    future.add_done_callback(_done)


def _setup_hotkeys(service: TTSService) -> HotkeyManager:
    actions = {
        "start": lambda: _schedule(service, service.start_bot),
        "stop": lambda: _schedule(service, service.stop_bot),
        "skip": lambda: service.skip(),
    }
    manager = HotkeyManager(actions)

    def apply(cfg) -> None:
        result = manager.apply(cfg.hotkeys.enabled, cfg.hotkeys.model_dump())
        service.hotkeys_status = result
        if not cfg.hotkeys.enabled:
            return
        if result["registered"]:
            parts = [f"{item['action']}={item['hotkey']}" for item in result["registered"]]
            service.log.info("[хоткеи] активны: %s", ", ".join(parts))
        for error in result["errors"]:
            service.log.warning("[хоткеи] %s", error)

    service.add_config_listener(lambda _old, new: apply(new))
    apply(service.store.get())
    return manager


def _install_ready_update_on_exit(service: TTSService) -> None:
    try:
        cfg = service.store.get()
        if not cfg.updates.auto_install:
            return
        status = service.update_manager.status()
        if status.get("state") != "ready" or not status.get("install_supported"):
            return
        service.update_manager.install(on_quit=None)
        service.log.info("[обновления] установка скачанного обновления при выходе")
    except Exception as exc:  # noqa: BLE001
        try:
            service.log.warning("[обновления] не удалось установить обновление при выходе: %s", exc)
        except Exception:
            pass


def _cleanup(service: TTSService, hotkeys: HotkeyManager, server: ServerThread) -> None:
    try:
        hotkeys.stop()
    except Exception:
        pass
    server.stop()
    _install_ready_update_on_exit(service)


def _ensure_std_streams() -> None:
    """В windowed-сборке без консоли sys.stdout/stderr = None; подменяем на devnull,
    чтобы сторонние библиотеки (uvicorn, httpx и т.п.) не падали на записи в поток."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def run_main(argv: list[str] | None = None) -> int:
    _ensure_std_streams()
    parser = argparse.ArgumentParser(prog="TwitchTTS", description="Twitch TTS — озвучка чата")
    parser.add_argument("--autostart", action="store_true", help="тихий старт в трей (для автозапуска Windows)")
    parser.add_argument("--no-window", action="store_true", help="только сервер, без окна и трея (отладка)")
    parser.add_argument("--version", action="store_true", help="показать версию")
    args = parser.parse_args(argv)

    if args.version:
        print(f"Twitch TTS {__version__}")
        return 0

    existing_port = _read_port_from_config()
    if not acquire_single_instance():
        if not args.autostart and not args.no_window:
            # Приложение уже работает (например, окно свёрнуто в трей): показываем
            # его окно, а не открываем вторую вкладку браузера. Вкладка — только
            # если существующий экземпляр запущен в режиме --no-window или старый.
            if not _show_existing_window(existing_port, read_api_token(paths.API_TOKEN_FILE)):
                webbrowser.open(f"http://127.0.0.1:{existing_port}/")
        return 0

    if args.autostart:
        os.environ["TTS_STARTUP_DELAY"] = str(AUTOSTART_BOT_DELAY)

    paths.ensure_runtime_dirs()
    try:
        service = TTSService()
    except Exception as exc:  # noqa: BLE001
        _show_error(f"Не удалось загрузить настройки: {exc}", silent=args.autostart or args.no_window)
        return 1

    cfg = service.store.get()
    port = cfg.server_port
    url = f"http://127.0.0.1:{port}/"
    # WebView2 кэширует index.html между пересборками; уникальный query заставляет
    # загрузить свежую панель со ссылками на актуальные assets.
    window_url = f"{url}?v={int(time.time())}"
    app = create_app(service)
    # При обычном запуске с окном откладываем автозапуск бота, пока не завершится
    # проверка обновлений и пользователь не решит, обновляться ли сейчас.
    service.defer_autostart_for_updates = bool(
        cfg.auto_start
        and cfg.updates.auto_check
        and not cfg.updates.auto_install
        and not args.autostart
        and not args.no_window
    )
    server = ServerThread(app, "127.0.0.1", port)
    try:
        server.start()
    except Exception as exc:  # noqa: BLE001
        _show_error(str(exc), silent=args.autostart or args.no_window)
        return 1

    hotkeys = _setup_hotkeys(service)
    service.log.info("[app] Twitch TTS %s запущен: %s", __version__, url)
    service.start_local_warmup()
    if cfg.updates.auto_check or cfg.updates.auto_install:
        try:
            service.update_manager.check()
        except Exception as exc:  # noqa: BLE001
            service.log.warning("[обновления] не удалось запустить проверку: %s", exc)

    if args.no_window:
        try:
            server.thread.join()
        except KeyboardInterrupt:
            pass
        finally:
            _cleanup(service, hotkeys, server)
        return 0

    try:
        import webview
    except Exception as exc:  # noqa: BLE001
        if args.autostart:
            # Тихий старт в трей без окна: панель откроется в браузере по клику.
            service.log.warning("[окно] pywebview недоступен (%s), работаю в трее", exc)

            def on_open_browser() -> None:
                webbrowser.open(window_url)

            def on_quit_tray(icon=None, item=None) -> None:
                if icon is not None:
                    icon.stop()

            tray = _make_tray(on_open_browser, lambda: service.skip(), on_quit_tray)
            try:
                tray.run()
            except Exception as tray_exc:  # noqa: BLE001
                service.log.warning("[трей] не удалось запустить иконку в трее: %s", tray_exc)
                try:
                    server.thread.join()
                except KeyboardInterrupt:
                    pass
            finally:
                _cleanup(service, hotkeys, server)
            return 0
        service.log.warning("[окно] pywebview недоступен (%s), открываю в браузере", exc)
        webbrowser.open(window_url)
        try:
            server.thread.join()
        except KeyboardInterrupt:
            pass
        finally:
            _cleanup(service, hotkeys, server)
        return 0

    state: dict[str, Any] = {
        "quitting": False,
        "window": None,
        "tray": None,
        "tray_started": False,
        "stop_event": threading.Event(),
    }

    def show_window() -> bool:
        window = state["window"]
        if window is None or state["quitting"]:
            return False
        try:
            window.restore()
        except Exception:
            pass
        try:
            window.show()
            return True
        except Exception as exc:  # noqa: BLE001
            service.log.warning("[окно] не удалось показать окно: %s", exc)
            return False

    def on_open() -> None:
        if not show_window():
            webbrowser.open(window_url)

    def on_quit(icon=None, item=None) -> None:
        state["quitting"] = True
        state["stop_event"].set()
        window = state["window"]
        if window is not None:
            try:
                window.destroy()
            except Exception:
                pass
        tray = state["tray"]
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass

    # Второй запуск exe и клик по трею показывают это же окно (а не вкладку браузера).
    service.on_show_window = show_window
    service.on_quit_app = on_quit
    try:
        # В автозапуске окно создаётся скрытым: приложение тихо живёт в трее,
        # а окно появляется по клику на иконку или при повторном запуске exe.
        window = webview.create_window(
            "Twitch TTS",
            window_url,
            width=1220,
            height=800,
            min_size=(980, 660),
            background_color="#0e0e10",
            hidden=bool(args.autostart),
            focus=not args.autostart,
        )
        state["window"] = window

        def on_closing():
            if state["quitting"]:
                return True
            # Закрытие окна прячет его в трей; процесс продолжает озвучку.
            try:
                window.hide()
            except Exception:
                pass
            return False

        window.events.closing += on_closing
        tray = _make_tray(on_open, lambda: service.skip(), on_quit)
        state["tray"] = tray
        tray.run_detached()
        state["tray_started"] = True
        # Постоянная папка WebView2: private_mode=True в pywebview использует
        # TemporaryDirectory().name, который сразу удаляется сборщиком мусора,
        # и окно иногда остаётся серым без запуска WebView2.
        webview_data_dir = paths.DATA_DIR / "webview2"
        webview.start(
            gui="edgechromium",
            private_mode=False,
            storage_path=str(webview_data_dir),
        )
    except Exception as exc:  # noqa: BLE001
        service.log.warning("[окно] не удалось открыть окно приложения (%s)", exc)
        state["window"] = None
        if not state["quitting"]:
            if not args.autostart:
                webbrowser.open(url)
            if state["tray_started"]:
                # Трей уже работает; окно не поднимется — по клику откроется браузер.
                state["stop_event"].wait()
            else:
                # Окна нет — работаем через трей (клик открывает браузер), пока не нажмут «Выход».
                try:
                    tray = _make_tray(on_open, lambda: service.skip(), on_quit)
                    state["tray"] = tray
                    tray.run()
                except Exception as tray_exc:  # noqa: BLE001
                    service.log.warning("[трей] не удалось запустить иконку в трее: %s", tray_exc)
                    try:
                        server.thread.join()
                    except KeyboardInterrupt:
                        pass
    finally:
        tray = state.get("tray")
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        service.on_show_window = None
        service.on_quit_app = None
        _cleanup(service, hotkeys, server)
    return 0
