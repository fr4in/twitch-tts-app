from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from tools.release import (
    ReleaseError,
    build_release_archive,
    release_extras,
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


def make_extras(tmp_path: Path) -> list[tuple[str, Path]]:
    extras: list[tuple[str, Path]] = []
    for name in ("install_models.ps1", "MODELS.txt", "LICENSE"):
        path = tmp_path / name
        path.write_text(f"content of {name}\n", encoding="utf-8")
        extras.append((name, path))
    return extras


def test_build_release_archive_layout_and_manifest(tmp_path: Path) -> None:
    app = make_clean_app(tmp_path)
    release = tmp_path / "dist_release"
    archive = build_release_archive(app, release, "0.3.0", extras=make_extras(tmp_path))
    assert archive.name == "TwitchTTS-v0.3.0-win64.zip"
    assert archive.is_file()
    assert not (release / "TwitchTTS-v0.3.0-update.zip").exists()
    with zipfile.ZipFile(archive) as handle:
        names = set(handle.namelist())
        assert "TwitchTTS/TwitchTTS.exe" in names
        assert "TwitchTTS/_internal/runtime.bin" in names
        assert "TwitchTTS/install_models.ps1" in names
        assert "TwitchTTS/MODELS.txt" in names
        assert "TwitchTTS/LICENSE" in names
        # Локальные модели в публичный архив не попадают.
        assert not any(name.startswith("TwitchTTS/models/") for name in names)
        assert not any(name.startswith("models/") for name in names)

    manifest_path = write_update_manifest(
        tmp_path, "0.3.0", archive, notes_ru="Заметки", notes_en="Notes"
    )
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["version"] == "0.3.0"
    assert data["url"].endswith("/releases/download/v0.3.0/TwitchTTS-v0.3.0-win64.zip")
    assert data["sha256"] == sha256_file(archive)
    assert data["size"] == archive.stat().st_size
    assert data["notes_ru"] == "Заметки"
    assert data["notes_en"] == "Notes"


def test_release_rejects_runtime_files_in_clean_build(tmp_path: Path) -> None:
    app = make_clean_app(tmp_path)
    (app / "config.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ReleaseError, match="config.json"):
        validate_clean_build(app)
    with pytest.raises(ReleaseError):
        build_release_archive(app, tmp_path / "dist_release", "0.3.0", extras=make_extras(tmp_path))

    app2 = tmp_path / "other" / "TwitchTTS"
    app2.mkdir(parents=True)
    with pytest.raises(ReleaseError, match="TwitchTTS.exe"):
        validate_clean_build(app2)


def test_release_rejects_missing_extra_files(tmp_path: Path) -> None:
    app = make_clean_app(tmp_path)
    missing = tmp_path / "no-such-script.ps1"
    with pytest.raises(ReleaseError, match="install_models.ps1"):
        build_release_archive(
            app,
            tmp_path / "dist_release",
            "0.3.0",
            extras=[("install_models.ps1", missing)],
        )


def test_release_extras_from_repo_root_are_present() -> None:
    extras = release_extras()
    assert [arcname for arcname, _ in extras] == ["install_models.ps1", "MODELS.txt", "LICENSE"]
    assert all(path.is_file() for _, path in extras)
