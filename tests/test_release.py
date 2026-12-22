from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from tools.release import (
    ReleaseError,
    build_release_archives,
    sha256_file,
    validate_clean_build,
    write_update_manifest,
)


def make_clean_app(tmp_path: Path) -> Path:
    app = tmp_path / "dist_clean" / "TwitchTTS"
    (app / "_internal").mkdir(parents=True)
    (app / "models" / "m").mkdir(parents=True)
    (app / "TwitchTTS.exe").write_bytes(b"MZ-exe")
    (app / "_internal" / "runtime.bin").write_bytes(b"runtime")
    (app / "models" / "m" / "model.onnx").write_bytes(b"model")
    return app


def test_build_release_archives_layout_and_manifest(tmp_path: Path) -> None:
    app = make_clean_app(tmp_path)
    release = tmp_path / "dist_release"
    full_zip, update_zip = build_release_archives(app, release, "0.3.0")
    with zipfile.ZipFile(full_zip) as archive:
        names = set(archive.namelist())
        assert "TwitchTTS/TwitchTTS.exe" in names
        assert "TwitchTTS/_internal/runtime.bin" in names
        assert "TwitchTTS/models/m/model.onnx" in names
    with zipfile.ZipFile(update_zip) as archive:
        names = set(archive.namelist())
        assert "TwitchTTS.exe" in names
        assert "_internal/runtime.bin" in names
        assert not any(name.startswith("models/") for name in names)

    manifest_path = write_update_manifest(
        tmp_path, "0.3.0", update_zip, notes_ru="Заметки", notes_en="Notes"
    )
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["version"] == "0.3.0"
    assert data["url"].endswith("/releases/download/v0.3.0/TwitchTTS-v0.3.0-update.zip")
    assert data["sha256"] == sha256_file(update_zip)
    assert data["size"] == update_zip.stat().st_size
    assert data["notes_ru"] == "Заметки"


def test_release_rejects_runtime_files_in_clean_build(tmp_path: Path) -> None:
    app = make_clean_app(tmp_path)
    (app / "config.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ReleaseError, match="config.json"):
        validate_clean_build(app)
    with pytest.raises(ReleaseError):
        build_release_archives(app, tmp_path / "dist_release", "0.3.0")

    app2 = tmp_path / "other" / "TwitchTTS"
    app2.mkdir(parents=True)
    with pytest.raises(ReleaseError, match="TwitchTTS.exe"):
        validate_clean_build(app2)
