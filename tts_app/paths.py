"""Пути приложения.

Все пути считаются от каталога приложения (рядом с exe в сборке,
корень репозитория при запуске из исходников), а не от текущей
рабочей директории. Поэтому автозапуск из планировщика/реестра
с любой рабочей папкой находит конфиг и модели одинаково.

Приложение portable: config.json, data/, logs/, models/ и audio_cache/
создаются рядом с exe/корнем репозитория, поэтому папке приложения нужен
доступ на запись — не размещайте её в Program Files.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_dir() -> Path:
    """Каталог ресурсов, упакованных внутрь сборки (web_dist, overlay)."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return base_dir()


BASE_DIR = base_dir()
DATA_DIR = BASE_DIR / "data"
MODELS_DIR = BASE_DIR / "models"
LOGS_DIR = BASE_DIR / "logs"
AUDIO_CACHE_DIR = BASE_DIR / "audio_cache"

CONFIG_FILE = BASE_DIR / "config.json"
LEGACY_USERS_FILE = BASE_DIR / "users.json"
TOKENS_FILE = DATA_DIR / "tokens.json"
API_TOKEN_FILE = DATA_DIR / "api_token"
DB_FILE = DATA_DIR / "tts.db"

WEB_DIST_DIR = resource_dir() / "tts_app" / "web_dist"
OVERLAY_FILE = resource_dir() / "overlay" / "index.html"
ICON_FILE = resource_dir() / "tts_app" / "assets" / "icon.png"


def ensure_runtime_dirs(data_dir: Path | None = None, logs_dir: Path | None = None) -> None:
    for directory in (data_dir or DATA_DIR, logs_dir or LOGS_DIR):
        os.makedirs(directory, exist_ok=True)
