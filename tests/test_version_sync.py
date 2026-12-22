from __future__ import annotations

import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def version_sources() -> dict[str, str]:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    package = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((ROOT / "frontend" / "package-lock.json").read_text(encoding="utf-8"))
    update = json.loads((ROOT / "update.json").read_text(encoding="utf-8"))
    init_text = (ROOT / "tts_app" / "__init__.py").read_text(encoding="utf-8")
    version_line = next(line for line in init_text.splitlines() if line.startswith("__version__"))
    init_version = version_line.split("=", 1)[1].strip().strip("\"'")
    return {
        "VERSION": (ROOT / "VERSION").read_text(encoding="utf-8").strip(),
        "tts_app/__init__.py": init_version,
        "pyproject.toml": str(pyproject["project"]["version"]),
        "frontend/package.json": str(package["version"]),
        "frontend/package-lock.json": str(lock["version"]),
        "frontend/package-lock.json packages['']": str(lock["packages"][""]["version"]),
        "update.json": str(update["version"]),
    }


def test_version_is_synced_across_project_files() -> None:
    versions = version_sources()
    assert len(set(versions.values())) == 1, versions
