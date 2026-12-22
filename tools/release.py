#!/usr/bin/env python3
"""Подготовка релизных архивов и манифеста обновлений.

Пример:
    .\\.venv\\Scripts\\python.exe tools\\release.py --build --notes-ru "Что нового"
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_REPO = "fr4in/twitch-tts-app"
FORBIDDEN_TOP_LEVEL = ("config.json", "users.json", "data", "logs", "audio_cache", ".tmp")
RUNTIME_FILES = ("TwitchTTS.exe", "_internal")


class ReleaseError(RuntimeError):
    pass


def load_version(root: Path = ROOT) -> str:
    return (Path(root) / "VERSION").read_text(encoding="utf-8").strip()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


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


def _add_tree(archive: zipfile.ZipFile, source: Path, arc_prefix: str) -> None:
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(source)
        archive.write(path, (Path(arc_prefix) / rel).as_posix())


def build_release_archives(
    app_dir: Path,
    release_dir: Path,
    version: str,
) -> tuple[Path, Path]:
    app_dir = Path(app_dir)
    release_dir = Path(release_dir)
    validate_clean_build(app_dir)
    release_dir.mkdir(parents=True, exist_ok=True)
    full_zip = release_dir / f"TwitchTTS-v{version}-win64.zip"
    update_zip = release_dir / f"TwitchTTS-v{version}-update.zip"

    tmp_full = full_zip.with_suffix(full_zip.suffix + ".part")
    with zipfile.ZipFile(tmp_full, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        _add_tree(archive, app_dir, "TwitchTTS")
    os.replace(tmp_full, full_zip)

    tmp_update = update_zip.with_suffix(update_zip.suffix + ".part")
    with zipfile.ZipFile(tmp_update, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name in RUNTIME_FILES:
            source = app_dir / name
            if source.is_dir():
                _add_tree(archive, source, name)
            elif source.is_file():
                archive.write(source, name)
    os.replace(tmp_update, update_zip)
    return full_zip, update_zip


def write_update_manifest(
    root: Path,
    version: str,
    update_zip: Path,
    *,
    repo: str = DEFAULT_REPO,
    notes_ru: str = "",
    notes_en: str = "",
) -> Path:
    update_zip = Path(update_zip)
    manifest = {
        "version": version,
        "url": (
            f"https://github.com/{repo}/releases/download/v{version}/{update_zip.name}"
        ),
        "sha256": sha256_file(update_zip),
        "size": update_zip.stat().st_size,
        "notes_ru": notes_ru,
        "notes_en": notes_en,
    }
    path = Path(root) / "update.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Собрать релизные zip и update.json")
    parser.add_argument("--version", default=load_version(ROOT), help="версия (по умолчанию из VERSION)")
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub-репозиторий owner/name")
    parser.add_argument("--build", action="store_true", help="сначала выполнить build.ps1 -Clean")
    parser.add_argument("--notes-ru", default="", help="заметки к релизу (RU)")
    parser.add_argument("--notes-en", default="", help="заметки к релизу (EN)")
    parser.add_argument("--manifest-only", action="store_true", help="не пересобирать архивы")
    args = parser.parse_args(argv)
    if args.build:
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "build.ps1"), "-Clean"],
            cwd=ROOT,
            check=True,
        )
    dist_clean = ROOT / "dist_clean" / "TwitchTTS"
    release_dir = ROOT / "dist_release"
    version = str(args.version).strip().lstrip("v")
    full_zip = release_dir / f"TwitchTTS-v{version}-win64.zip"
    update_zip = release_dir / f"TwitchTTS-v{version}-update.zip"
    if not args.manifest_only:
        full_zip, update_zip = build_release_archives(dist_clean, release_dir, version)
    if not update_zip.is_file():
        print(f"Нет архива обновления {update_zip}; сначала соберите релиз без --manifest-only.")
        return 1
    manifest_path = write_update_manifest(
        ROOT,
        version,
        update_zip,
        repo=args.repo,
        notes_ru=args.notes_ru,
        notes_en=args.notes_en,
    )
    print(f"Full archive:   {full_zip} ({full_zip.stat().st_size / 1024**3:.2f} GB)")
    print(f"Update archive: {update_zip} ({update_zip.stat().st_size / 1024**3:.2f} GB)")
    print(f"Manifest:       {manifest_path}")
    print(
        "Дальше: загрузите оба архива в GitHub Release "
        f"v{version} и закоммитьте update.json."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
