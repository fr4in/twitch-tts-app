"""Проверка и установка обновлений приложения через GitHub-релизы.

Манифест `update.json` лежит в корне публичного репозитория; архив обновления
скачивается по HTTPS, проверяется по SHA-256 и распаковывается во временную
папку. Замену файлов выполняет отдельный PowerShell-скрипт после выхода
приложения, чтобы не блокировать работающий exe.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from . import __version__

DEFAULT_MANIFEST_URL = "https://raw.githubusercontent.com/fr4in/twitch-tts-app/main/update.json"


def default_manifest_url() -> str:
    return str(os.environ.get("TTS_UPDATE_URL") or "").strip() or DEFAULT_MANIFEST_URL


def is_loopback_url(url: str) -> bool:
    host = (urlparse(str(url or "")).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def _http_client(
    url: str,
    *,
    timeout: httpx.Timeout,
    transport: httpx.BaseTransport | None,
) -> httpx.Client:
    # Системный прокси (WinINET/реестр) не должен перехватывать локальный манифест
    # при проверке обновлений через TTS_UPDATE_URL.
    return httpx.Client(
        timeout=timeout,
        transport=transport,
        follow_redirects=True,
        trust_env=not is_loopback_url(url),
    )
APP_EXE = "TwitchTTS.exe"
APP_INTERNAL = "_internal"
MAX_MANIFEST_BYTES = 256 * 1024
MAX_UPDATE_BYTES = 2 * 1024**3
MAX_UNCOMPRESSED_BYTES = 4 * 1024**3
CHECK_TIMEOUT = 12.0
DOWNLOAD_TIMEOUT = 60.0
PROGRESS_INTERVAL_SEC = 0.15
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_BUSY_STATES = ("checking", "downloading", "installing")


class UpdateError(RuntimeError):
    """Понятная пользователю ошибка проверки/загрузки обновления."""


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    url: str = ""
    sha256: str = ""
    size: int = 0
    notes_ru: str = ""
    notes_en: str = ""


UPDATER_SCRIPT = r"""param(
    [Parameter(Mandatory=$true)][int]$WaitPid,
    [Parameter(Mandatory=$true)][string]$Source,
    [Parameter(Mandatory=$true)][string]$Target,
    [Parameter(Mandatory=$true)][string]$ExeName,
    [string]$Cleanup = ""
)
$ErrorActionPreference = "Stop"
$logPath = Join-Path $env:TEMP "TwitchTTS-update.log"
function Write-Log([string]$Text) {
    try { Add-Content -Path $logPath -Value ("[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Text) -Encoding UTF8 } catch {}
}
$targetExe = Join-Path $Target $ExeName
$targetInternal = Join-Path $Target "_internal"
$backup = Join-Path $Target "_update_backup"
try {
    Write-Log "waiting for pid $WaitPid"
    $deadline = (Get-Date).AddSeconds(60)
    while ((Get-Process -Id $WaitPid -ErrorAction SilentlyContinue) -and ((Get-Date) -lt $deadline)) {
        Start-Sleep -Milliseconds 250
    }
    Start-Sleep -Milliseconds 500
    if (Test-Path $backup) { Remove-Item -Recurse -Force $backup -ErrorAction SilentlyContinue }
    New-Item -ItemType Directory -Force -Path $backup | Out-Null
    $movedExe = $false
    $movedInternal = $false
    try {
        if (Test-Path $targetExe) { Move-Item -Force $targetExe (Join-Path $backup $ExeName); $movedExe = $true }
        if (Test-Path $targetInternal) { Move-Item -Force $targetInternal (Join-Path $backup "_internal"); $movedInternal = $true }
        Copy-Item -Force (Join-Path $Source $ExeName) $targetExe
        Copy-Item -Recurse -Force (Join-Path $Source "_internal") $targetInternal
        $sourceModels = Join-Path $Source "models"
        if ((Test-Path $sourceModels) -and -not (Test-Path (Join-Path $Target "models"))) {
            Copy-Item -Recurse -Force $sourceModels (Join-Path $Target "models")
        }
        foreach ($extra in @("install_models.ps1", "MODELS.txt", "LICENSE")) {
            $srcExtra = Join-Path $Source $extra
            if (Test-Path $srcExtra) { Copy-Item -Force $srcExtra (Join-Path $Target $extra) }
        }
        Remove-Item -Recurse -Force $backup -ErrorAction SilentlyContinue
        Write-Log "update applied"
    } catch {
        Write-Log ("update failed: " + $_.Exception.Message)
        Remove-Item -Force $targetExe -ErrorAction SilentlyContinue
        Remove-Item -Recurse -Force $targetInternal -ErrorAction SilentlyContinue
        if ($movedExe -and (Test-Path (Join-Path $backup $ExeName))) { Move-Item -Force (Join-Path $backup $ExeName) $targetExe }
        if ($movedInternal -and (Test-Path (Join-Path $backup "_internal"))) { Move-Item -Force (Join-Path $backup "_internal") $targetInternal }
        Remove-Item -Recurse -Force $backup -ErrorAction SilentlyContinue
    }
} catch {
    Write-Log ("fatal: " + $_.Exception.Message)
} finally {
    if (Test-Path $targetExe) {
        try { Start-Process -FilePath $targetExe -WorkingDirectory $Target | Out-Null } catch { Write-Log ("restart failed: " + $_.Exception.Message) }
    }
    if ($Cleanup -and (Test-Path $Cleanup)) {
        try { Remove-Item -Recurse -Force $Cleanup -ErrorAction SilentlyContinue } catch {}
    }
}
"""


def parse_version(value: str) -> tuple[int, int, int]:
    match = _VERSION_RE.match(str(value or "").strip())
    if not match:
        raise UpdateError(f"некорректная версия: {value!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def is_newer(remote_version: str, current_version: str) -> bool:
    return parse_version(remote_version) > parse_version(current_version)


def manifest_from_dict(data: Any) -> UpdateInfo:
    if not isinstance(data, dict):
        raise UpdateError("манифест обновления повреждён")
    version = str(data.get("version") or "").strip()
    parse_version(version)
    url = str(data.get("url") or "").strip()
    sha256 = str(data.get("sha256") or "").strip().lower()
    if url and not url.lower().startswith("https://"):
        raise UpdateError("ссылка на обновление должна использовать HTTPS")
    if sha256 and not _SHA256_RE.match(sha256):
        raise UpdateError("некорректная контрольная сумма обновления")
    try:
        size = int(data.get("size") or 0)
    except (TypeError, ValueError):
        raise UpdateError("некорректный размер обновления") from None
    if size < 0:
        raise UpdateError("некорректный размер обновления")
    return UpdateInfo(
        version=version,
        url=url,
        sha256=sha256,
        size=size,
        notes_ru=str(data.get("notes_ru") or ""),
        notes_en=str(data.get("notes_en") or ""),
    )


def fetch_manifest(
    manifest_url: str = DEFAULT_MANIFEST_URL,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout: float = CHECK_TIMEOUT,
) -> UpdateInfo:
    headers = {
        "User-Agent": f"TwitchTTS/{__version__}",
        "Accept": "application/json",
        "Cache-Control": "no-cache",
    }
    try:
        timeout = httpx.Timeout(timeout, connect=5.0)
        with _http_client(manifest_url, timeout=timeout, transport=transport) as client:
            with client.stream(
                "GET", manifest_url, headers=headers, params={"_": str(int(time.time()))}
            ) as response:
                if response.status_code != 200:
                    raise UpdateError(f"сервер обновлений ответил HTTP {response.status_code}")
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > MAX_MANIFEST_BYTES:
                        raise UpdateError("манифест обновления слишком большой")
                    chunks.append(chunk)
    except UpdateError:
        raise
    except httpx.TimeoutException:
        raise UpdateError("сервер обновлений не ответил вовремя") from None
    except httpx.HTTPError as exc:
        raise UpdateError(f"не удалось проверить обновление: {exc}") from None
    try:
        data = json.loads(b"".join(chunks).decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise UpdateError("сервер обновлений вернул некорректный JSON") from None
    return manifest_from_dict(data)


def extract_update_zip(zip_path: Path, dest: Path) -> None:
    dest = Path(dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    total = 0
    try:
        with zipfile.ZipFile(zip_path) as archive:
            for member in archive.infolist():
                name = member.filename.replace("\\", "/")
                posix = PurePosixPath(name)
                if (
                    posix.is_absolute()
                    or not posix.parts
                    or any(part in ("", ".", "..") for part in posix.parts)
                    or ":" in posix.parts[0]
                ):
                    raise UpdateError("архив обновления содержит недопустимый путь")
                if member.is_dir():
                    continue
                total += member.file_size
                if total > MAX_UNCOMPRESSED_BYTES:
                    raise UpdateError("распакованный архив обновления слишком большой")
                target = (dest / Path(*posix.parts)).resolve()
                if dest not in target.parents:
                    raise UpdateError("архив обновления содержит недопустимый путь")
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, length=1024 * 1024)
    except UpdateError:
        raise
    except zipfile.BadZipFile:
        raise UpdateError("архив обновления повреждён") from None
    except OSError as exc:
        raise UpdateError(f"не удалось распаковать обновление: {exc}") from None


def download_and_stage(
    info: UpdateInfo,
    updates_dir: Path,
    *,
    transport: httpx.BaseTransport | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> Path:
    if not info.url.lower().startswith("https://"):
        raise UpdateError("в манифесте обновления нет HTTPS-ссылки на архив")
    if not _SHA256_RE.match(info.sha256):
        raise UpdateError("в манифесте обновления нет корректной контрольной суммы")
    safe_version = info.version.strip().lstrip("v")
    parse_version(safe_version)
    updates_dir = Path(updates_dir)
    version_dir = updates_dir / safe_version
    if version_dir.exists():
        shutil.rmtree(version_dir, ignore_errors=True)
    version_dir.mkdir(parents=True, exist_ok=True)
    zip_path = version_dir / f"TwitchTTS-{safe_version}.zip"
    part_path = zip_path.with_name(zip_path.name + ".part")
    hasher = hashlib.sha256()
    downloaded = 0
    total = int(info.size or 0)
    headers = {
        "User-Agent": f"TwitchTTS/{__version__}",
        "Accept": "application/octet-stream",
    }
    try:
        timeout = httpx.Timeout(DOWNLOAD_TIMEOUT, connect=10.0)
        with _http_client(info.url, timeout=timeout, transport=transport) as client:
            with client.stream("GET", info.url, headers=headers) as response:
                if response.status_code != 200:
                    raise UpdateError(f"не удалось скачать обновление: HTTP {response.status_code}")
                if not total:
                    try:
                        total = int(response.headers.get("content-length") or 0)
                    except ValueError:
                        total = 0
                with open(part_path, "wb") as handle:
                    for chunk in response.iter_bytes(chunk_size=256 * 1024):
                        if not chunk:
                            continue
                        downloaded += len(chunk)
                        if downloaded > MAX_UPDATE_BYTES:
                            raise UpdateError("архив обновления слишком большой")
                        handle.write(chunk)
                        hasher.update(chunk)
                        if progress is not None:
                            progress(downloaded, total)
        if info.size and downloaded != info.size:
            raise UpdateError("размер скачанного обновления не совпадает с манифестом")
        if hasher.hexdigest() != info.sha256:
            raise UpdateError("контрольная сумма обновления не совпадает")
        os.replace(part_path, zip_path)
        stage_dir = version_dir / "stage"
        extract_update_zip(zip_path, stage_dir)
        root = stage_dir
        if (stage_dir / "TwitchTTS" / APP_EXE).is_file():
            root = stage_dir / "TwitchTTS"
        if not (root / APP_EXE).is_file() or not (root / APP_INTERNAL).is_dir():
            raise UpdateError("в архиве обновления нет TwitchTTS.exe или _internal")
        return root
    except UpdateError:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    except httpx.TimeoutException:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise UpdateError("не удалось скачать обновление: превышено время ожидания") from None
    except httpx.HTTPError as exc:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise UpdateError(f"не удалось скачать обновление: {exc}") from None
    except OSError as exc:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise UpdateError(f"ошибка записи обновления: {exc}") from None


def write_updater_script(path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(UPDATER_SCRIPT, encoding="utf-8")
    return path


def launch_updater(
    script_path: Path,
    staging_root: Path,
    target_dir: Path,
    *,
    exe_name: str = APP_EXE,
    cleanup_dir: Path | None = None,
    wait_pid: int | None = None,
) -> None:
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    if not powershell:
        raise UpdateError("не найден PowerShell для установки обновления")
    command = [
        powershell,
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-WindowStyle",
        "Hidden",
        "-File",
        str(script_path),
        "-WaitPid",
        str(os.getpid() if wait_pid is None else int(wait_pid)),
        "-Source",
        str(staging_root),
        "-Target",
        str(target_dir),
        "-ExeName",
        exe_name,
    ]
    if cleanup_dir is not None:
        command += ["-Cleanup", str(cleanup_dir)]
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    try:
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=flags,
        )
    except OSError as exc:
        raise UpdateError(f"не удалось запустить установщик обновления: {exc}") from None


class UpdateManager:
    """Состояние проверки/загрузки/установки обновления."""

    def __init__(
        self,
        *,
        current_version: str | None = None,
        manifest_url: str | None = None,
        transport: httpx.BaseTransport | None = None,
        install_dir: Path | None = None,
        updates_dir: Path | None = None,
        frozen: bool | None = None,
        on_state: Callable[[dict[str, Any]], None] | None = None,
        launcher: Callable[..., None] | None = None,
    ) -> None:
        self.current_version = str(current_version or __version__)
        self.manifest_url = manifest_url or default_manifest_url()
        self._transport = transport
        self._frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
        if install_dir is not None:
            self._install_dir: Path | None = Path(install_dir)
        elif self._frozen:
            self._install_dir = Path(sys.executable).resolve().parent
        else:
            self._install_dir = None
        default_updates = (
            Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "TwitchTTS" / "updates"
        )
        self._updates_dir = Path(updates_dir) if updates_dir is not None else default_updates
        self._on_state = on_state
        self._launcher = launcher or launch_updater
        self._lock = threading.RLock()
        self._info: UpdateInfo | None = None
        self._staged_dir: Path | None = None
        self._state: dict[str, Any] = {
            "state": "idle",
            "current_version": self.current_version,
            "latest_version": "",
            "notes_ru": "",
            "notes_en": "",
            "message": "",
            "progress": 0.0,
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "can_install": False,
            "install_supported": bool(self._frozen and self._install_dir is not None),
            "checked_at": None,
        }

    def set_on_state(self, callback: Callable[[dict[str, Any]], None] | None) -> None:
        with self._lock:
            self._on_state = callback

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def _set(self, **fields: Any) -> dict[str, Any]:
        with self._lock:
            self._state.update(fields)
            self._state["can_install"] = bool(
                self._state["state"] == "ready" and self._state["install_supported"]
            )
            state = dict(self._state)
            callback = self._on_state
        if callback is not None:
            try:
                callback(state)
            except Exception:  # noqa: BLE001
                pass
        return state

    def _begin_busy(self, state: str, message: str) -> dict[str, Any]:
        with self._lock:
            self._state.update(
                state=state,
                message=message,
                progress=0.0,
                downloaded_bytes=0,
                total_bytes=0,
                can_install=False,
            )
            snapshot = dict(self._state)
            callback = self._on_state
        if callback is not None:
            try:
                callback(snapshot)
            except Exception:  # noqa: BLE001
                pass
        return snapshot

    def check(self, *, background: bool = True) -> dict[str, Any]:
        with self._lock:
            if self._state["state"] in _BUSY_STATES:
                return dict(self._state)
            self._info = None
            self._staged_dir = None
            self._state.update(
                state="checking",
                latest_version="",
                notes_ru="",
                notes_en="",
                message="Проверка обновлений…",
                progress=0.0,
                downloaded_bytes=0,
                total_bytes=0,
                can_install=False,
            )
            snapshot = dict(self._state)
            callback = self._on_state
        if callback is not None:
            try:
                callback(snapshot)
            except Exception:  # noqa: BLE001
                pass
        if not background:
            self._check_worker()
            return self.status()
        threading.Thread(target=self._check_worker, name="tts-update-check", daemon=True).start()
        return snapshot

    def _check_worker(self) -> None:
        try:
            info = fetch_manifest(
                self.manifest_url,
                transport=self._transport,
            )
            if is_newer(info.version, self.current_version):
                if not info.url or not info.sha256:
                    raise UpdateError("в манифесте обновления нет ссылки или контрольной суммы")
                with self._lock:
                    self._info = info
                self._set(
                    state="available",
                    latest_version=info.version,
                    notes_ru=info.notes_ru,
                    notes_en=info.notes_en,
                    message=f"Доступно обновление {info.version}",
                    checked_at=time.time(),
                )
            else:
                self._set(
                    state="up_to_date",
                    latest_version=info.version,
                    notes_ru="",
                    notes_en="",
                    message=f"Установлена последняя версия ({self.current_version})",
                    checked_at=time.time(),
                )
        except UpdateError as exc:
            self._set(state="error", message=str(exc), checked_at=time.time())
        except Exception as exc:  # noqa: BLE001
            self._set(
                state="error",
                message=f"Ошибка проверки обновлений: {exc}",
                checked_at=time.time(),
            )

    def download(self, *, background: bool = True) -> dict[str, Any]:
        with self._lock:
            if self._state["state"] in _BUSY_STATES:
                return dict(self._state)
            info = self._info
            if info is None or self._state["state"] not in ("available", "error"):
                raise UpdateError("нет доступного обновления для скачивания")
            self._staged_dir = None
        snapshot = self._begin_busy("downloading", "Скачивание обновления…")
        if not background:
            self._download_worker(info)
            return self.status()
        threading.Thread(
            target=self._download_worker,
            args=(info,),
            name="tts-update-download",
            daemon=True,
        ).start()
        return snapshot

    def _download_worker(self, info: UpdateInfo) -> None:
        last_emit = 0.0

        def on_progress(downloaded: int, total: int) -> None:
            nonlocal last_emit
            now = time.monotonic()
            if total > 0 and downloaded < total and now - last_emit < PROGRESS_INTERVAL_SEC:
                return
            last_emit = now
            percent = round(100.0 * downloaded / total, 1) if total > 0 else 0.0
            self._set(
                progress=percent,
                downloaded_bytes=downloaded,
                total_bytes=total,
                message="Скачивание обновления…",
            )

        try:
            staged = download_and_stage(
                info,
                self._updates_dir,
                transport=self._transport,
                progress=on_progress,
            )
            with self._lock:
                self._staged_dir = staged
            self._set(
                state="ready",
                progress=100.0,
                message="Обновление скачано и готово к установке",
            )
        except UpdateError as exc:
            self._set(state="error", message=str(exc))
        except Exception as exc:  # noqa: BLE001
            self._set(state="error", message=f"Ошибка загрузки обновления: {exc}")

    def install(
        self,
        *,
        on_quit: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._state["state"] != "ready" or self._info is None or self._staged_dir is None:
                raise UpdateError("обновление ещё не скачано")
            if not self._frozen or self._install_dir is None:
                raise UpdateError("установка обновления доступна только в собранном приложении")
            info = self._info
            staged = self._staged_dir
            target = self._install_dir
        script_path = write_updater_script(self._updates_dir / "_runner" / "update.ps1")
        cleanup_dir = self._updates_dir / info.version.strip().lstrip("v")
        try:
            self._launcher(
                script_path,
                staged,
                target,
                exe_name=APP_EXE,
                cleanup_dir=cleanup_dir,
                wait_pid=os.getpid(),
            )
        except UpdateError as exc:
            self._set(state="error", message=str(exc))
            raise
        except Exception as exc:  # noqa: BLE001
            message = f"не удалось запустить установщик обновления: {exc}"
            self._set(state="error", message=message)
            raise UpdateError(message) from None
        state = self._set(
            state="installing",
            message="Установка обновления… приложение перезапустится",
        )
        if on_quit is not None:
            threading.Timer(0.8, on_quit).start()
        return state
