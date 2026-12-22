from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

from tts_app.config import Config, ConfigStore
from tts_app.events import EventBus
from tts_app.server import create_app
from tts_app.service import TTSService
from tts_app.tts.registry import VoiceRegistry
from tts_app.voice_aliases import PIPER_VOICES, SUPERTONIC_VOICES


def _create_models(models_dir: Path) -> None:
    onnx_dir = models_dir / "supertonic-3" / "onnx"
    onnx_dir.mkdir(parents=True)
    (onnx_dir / "tts.json").write_text("{}", encoding="utf-8")
    styles_dir = models_dir / "supertonic-3" / "voice_styles"
    styles_dir.mkdir(parents=True)
    for voice in SUPERTONIC_VOICES:
        (styles_dir / f"{voice}.json").write_text("{}", encoding="utf-8")
    piper_dir = models_dir / "piper"
    piper_dir.mkdir(parents=True)
    for voice in PIPER_VOICES:
        (piper_dir / f"ru_RU-{voice}-medium.onnx").write_bytes(b"")
        (piper_dir / f"ru_RU-{voice}-medium.onnx.json").write_text("{}", encoding="utf-8")


def test_models_status_reports_missing_and_installed(tmp_path: Path) -> None:
    models_dir = tmp_path / "models"
    registry = VoiceRegistry(models_dir, data_dir=tmp_path)
    status = registry.models_status()
    assert status["installed"] is False
    assert status["missing_supertonic"] == SUPERTONIC_VOICES
    assert status["missing_piper"] == PIPER_VOICES
    assert status["total_supertonic"] == 10
    assert status["total_piper"] == 5
    assert status["total_voices"] == 15
    assert status["command"] == (
        "powershell -NoProfile -ExecutionPolicy Bypass -File .\\tools\\install_models.ps1"
    )
    assert [source["label"] for source in status["sources"]] == ["Supertonic 3", "Piper voices"]
    assert status["sources"][0]["url"] == "https://huggingface.co/supertone-oss-archive/supertonic-3"
    assert status["sources"][1]["url"] == "https://huggingface.co/rhasspy/piper-voices"

    _create_models(models_dir)
    registry_full = VoiceRegistry(models_dir, data_dir=tmp_path)
    full = registry_full.models_status()
    assert full["installed"] is True
    assert full["missing_supertonic"] == []
    assert full["missing_piper"] == []


def test_models_status_detects_partial_install(tmp_path: Path) -> None:
    models_dir = tmp_path / "models"
    _create_models(models_dir)
    (models_dir / "piper" / "ru_RU-ruslan-medium.onnx.json").unlink()
    (models_dir / "supertonic-3" / "voice_styles" / "F3.json").unlink()
    status = VoiceRegistry(models_dir, data_dir=tmp_path).models_status()
    assert status["installed"] is False
    assert status["missing_supertonic"] == ["F3"]
    assert status["missing_piper"] == ["ruslan"]


def test_models_status_uses_bundled_script_when_frozen(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    status = VoiceRegistry(tmp_path / "models", data_dir=tmp_path).models_status()
    assert status["command"] == (
        "powershell -NoProfile -ExecutionPolicy Bypass -File .\\install_models.ps1"
    )


def test_api_voices_includes_models_status(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "config.json")
    store.save(Config(auto_start=False, channel="testchan"))
    svc = TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        models_dir=tmp_path / "models",
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
        data_dir=tmp_path,
    )
    try:
        with TestClient(create_app(svc), headers={"X-TTS-Token": svc.api_token}) as client:
            payload = client.get("/api/voices").json()
        assert set(payload) == {"default", "voices", "models"}
        assert payload["models"]["installed"] is False
        assert len(payload["models"]["missing_supertonic"]) == 10
        assert len(payload["models"]["missing_piper"]) == 5
    finally:
        svc.users.close()
