#!/usr/bin/env python3
"""Подготовка релизного архива и манифеста обновлений.

Пример:
    .\\.venv\\Scripts\\python.exe tools\\release.py --build --notes-ru "Что нового"
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_REPO = "fr4in/twitch-tts-app"
FORBIDDEN_TOP_LEVEL = ("config.json", "users.json", "data", "logs", "audio_cache", ".tmp")
# Локальные модели в публичный архив не входят: они скачиваются install_models.ps1.
EXCLUDED_TOP_LEVEL = ("models",)
# (имя в архиве, путь относительно корня репозитория)
RELEASE_EXTRAS = (
    ("install_models.ps1", "tools/install_models.ps1"),
    ("MODELS.txt", "tools/MODELS.txt"),
    ("LICENSE", "LICENSE"),
)
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_FORBIDDEN_ANYWHERE_NAMES = {
    "config.json",
    "users.json",
    "tokens.json",
    "cloud_tts.json",
    "fish_voices.json",
    "cloud_voices.json",
    "api_token",
}
_FORBIDDEN_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".pfx", ".key")
_FORBIDDEN_PREFIXES = (".env",)
_ALLOWED_PEM = {("_internal", "certifi", "cacert.pem")}


class ReleaseError(RuntimeError):
    pass


def load_version(root: Path = ROOT) -> str:
    return (Path(root) / "VERSION").read_text(encoding="utf-8").strip()


def normalize_version(value: str) -> str:
    version = str(value or "").strip().lstrip("v")
    if not _VERSION_RE.match(version):
        raise ReleaseError(f"некорректная версия релиза: {value!r} (ожидается X.Y.Z)")
    return version


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def release_extras(root: Path = ROOT) -> list[tuple[str, Path]]:
    extras: list[tuple[str, Path]] = []
    for arcname, rel in RELEASE_EXTRAS:
        path = Path(root) / rel
        if not path.is_file():
            raise ReleaseError(f"не найден файл для релиза: {path}")
        extras.append((arcname, path))
    return extras


def validate_clean_build(app_dir: Path) -> None:
    if not (app_dir / "TwitchTTS.exe").is_file():
        raise ReleaseError(f"в {app_dir} нет TwitchTTS.exe — сначала выполните build.ps1 -Clean")
    if not (app_dir / "_internal").is_dir():
        raise ReleaseError(f"в {app_dir} нет _internal — сборка неполная")
    for name in FORBIDDEN_TOP_LEVEL:
        if (app_dir / name).exists():
            raise ReleaseError(
                f"в чистой сборке найден {name}: релизный архив не должен содержать пользовательские данные"
            )
    for path in sorted(app_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(app_dir)
        name = path.name.lower()
        forbidden = (
            name in _FORBIDDEN_ANYWHERE_NAMES
            or name.startswith(_FORBIDDEN_PREFIXES)
            or name.endswith(_FORBIDDEN_SUFFIXES)
        )
        if not forbidden and name.endswith(".pem"):
            allowed = tuple(part.lower() for part in rel.parts) in _ALLOWED_PEM
            forbidden = not allowed
        if forbidden:
            raise ReleaseError(
                f"в чистой сборке найден подозрительный файл {rel.as_posix()}: "
                "релизный архив не должен содержать пользовательские данные или секреты"
            )


def _add_tree(
    archive: zipfile.ZipFile,
    source: Path,
    arc_prefix: str,
    *,
    exclude_top: tuple[str, ...] = (),
) -> None:
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(source)
        if exclude_top and rel.parts and rel.parts[0] in exclude_top:
            continue
        if "__pycache__" in rel.parts or path.suffix in (".pyc", ".pyo"):
            continue
        archive.write(path, (Path(arc_prefix) / rel).as_posix())


def build_release_archive(
    app_dir: Path,
    release_dir: Path,
    version: str,
    *,
    extras: list[tuple[str, Path]] | None = None,
) -> Path:
    app_dir = Path(app_dir)
    release_dir = Path(release_dir)
    validate_clean_build(app_dir)
    if extras is None:
        extras = release_extras(ROOT)
    for arcname, source in extras:
        if not Path(source).is_file():
            raise ReleaseError(f"не найден файл для архива: {arcname} ({source})")

    release_dir.mkdir(parents=True, exist_ok=True)
    archive_path = release_dir / f"TwitchTTS-v{version}-win64.zip"
    tmp_path = archive_path.with_suffix(archive_path.suffix + ".part")
    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        _add_tree(archive, app_dir, "TwitchTTS", exclude_top=EXCLUDED_TOP_LEVEL)
        for arcname, source in extras:
            archive.write(Path(source), (Path("TwitchTTS") / arcname).as_posix())
    os.replace(tmp_path, archive_path)
    return archive_path


def write_update_manifest(
    root: Path,
    version: str,
    archive: Path,
    *,
    repo: str = DEFAULT_REPO,
    notes_ru: str = "",
    notes_en: str = "",
) -> Path:
    archive = Path(archive)
    manifest = {
        "version": version,
        "url": (
            f"https://github.com/{repo}/releases/download/v{version}/{archive.name}"
        ),
        "sha256": sha256_file(archive),
        "size": archive.stat().st_size,
        "notes_ru": notes_ru,
        "notes_en": notes_en,
    }
    path = Path(root) / "update.json"
    _atomic_write_text(path, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Собрать релизный архив и update.json")
    parser.add_argument("--version", default=load_version(ROOT), help="версия (по умолчанию из VERSION)")
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub-репозиторий owner/name")
    parser.add_argument("--build", action="store_true", help="сначала выполнить build.ps1 -Clean")
    parser.add_argument("--notes-ru", default="", help="заметки к релизу (RU)")
    parser.add_argument("--notes-en", default="", help="заметки к релизу (EN)")
    parser.add_argument("--manifest-only", action="store_true", help="не пересобирать архив")
    args = parser.parse_args(argv)
    try:
        version = normalize_version(args.version)
    except ReleaseError as exc:
        parser.error(str(exc))
    if args.build:
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "build.ps1"), "-Clean"],
            cwd=ROOT,
            check=True,
        )
    dist_clean = ROOT / "dist_clean" / "TwitchTTS"
    release_dir = ROOT / "dist_release"
    archive = release_dir / f"TwitchTTS-v{version}-win64.zip"
    if not args.manifest_only:
        archive = build_release_archive(dist_clean, release_dir, version)
    if not archive.is_file():
        print(f"Нет релизного архива {archive}; сначала соберите релиз без --manifest-only.")
        return 1
    manifest_path = write_update_manifest(
        ROOT,
        version,
        archive,
        repo=args.repo,
        notes_ru=args.notes_ru,
        notes_en=args.notes_en,
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    print(f"Release archive: {archive} ({archive.stat().st_size / 1024**2:.1f} МБ)")
    print(f"SHA-256:         {manifest['sha256']}")
    print(f"Manifest:        {manifest_path}")
    print(
        "Дальше: загрузите архив в GitHub Release "
        f"v{version} и закоммитьте update.json."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
