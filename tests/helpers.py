from __future__ import annotations

from pathlib import Path

import pytest

from tts_app import paths
from tts_app.voice_aliases import PIPER_VOICES, SUPERTONIC_VOICES


def create_stub_models(models_dir: Path) -> Path:
    """Файлы-заглушки, чтобы каталог локальных голосов был полным без реальных моделей."""
    onnx_dir = models_dir / "supertonic-3" / "onnx"
    onnx_dir.mkdir(parents=True, exist_ok=True)
    (onnx_dir / "tts.json").write_text("{}", encoding="utf-8")
    styles_dir = models_dir / "supertonic-3" / "voice_styles"
    styles_dir.mkdir(parents=True, exist_ok=True)
    for voice in SUPERTONIC_VOICES:
        (styles_dir / f"{voice}.json").write_text("{}", encoding="utf-8")
    piper_dir = models_dir / "piper"
    piper_dir.mkdir(parents=True, exist_ok=True)
    for voice in PIPER_VOICES:
        (piper_dir / f"ru_RU-{voice}-medium.onnx").write_bytes(b"")
        (piper_dir / f"ru_RU-{voice}-medium.onnx.json").write_text("{}", encoding="utf-8")
    return models_dir


def has_local_models() -> bool:
    """Достаточно ли локальных моделей для тестов реального синтеза."""
    root = paths.MODELS_DIR
    supertonic = root / "supertonic-3"
    piper = root / "piper"
    required = (
        supertonic / "onnx" / "tts.json",
        supertonic / "onnx" / "vector_estimator.onnx",
        supertonic / "voice_styles" / "F1.json",
        piper / "ru_RU-natasha-medium.onnx",
        piper / "ru_RU-natasha-medium.onnx.json",
    )
    return all(path.is_file() for path in required)


requires_models = pytest.mark.skipif(
    not has_local_models(),
    reason="локальные модели TTS не установлены в models/",
)
