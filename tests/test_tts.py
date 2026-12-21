from __future__ import annotations

import threading
import time
from pathlib import Path

import numpy as np
import pytest

from tts_app import paths
from tts_app.tts.audio_utils import OUTPUT_RATE, float_to_pcm16_mono, pcm16_duration, pcm16_to_wav
from tts_app.tts.registry import VoiceRegistry

HAS_MODELS = (paths.MODELS_DIR / "supertonic-3").is_dir() and (paths.MODELS_DIR / "piper").is_dir()


def test_resample_and_wav_header() -> None:
    samples = np.sin(np.linspace(0, 2 * np.pi * 440, 44100, endpoint=False)).astype(np.float32) * 0.5
    pcm = float_to_pcm16_mono(samples, 44100, OUTPUT_RATE)
    duration = pcm16_duration(pcm, OUTPUT_RATE)
    assert abs(duration - 1.0) < 0.01
    wav = pcm16_to_wav(pcm, OUTPUT_RATE)
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    assert len(wav) == len(pcm) + 44


def test_registry_catalog_lists_voices() -> None:
    registry = VoiceRegistry()
    aliases = set(registry.available_aliases())
    assert {"f1", "m5", "irina", "natasha", "denis"}.issubset(aliases)
    info = registry.resolve("piper_irina")
    assert info is not None and info.alias == "irina" and info.engine == "piper"
    info2 = registry.resolve("supertonic_f1")
    assert info2 is not None and info2.alias == "f1" and info2.engine == "supertonic"
    assert registry.resolve("robot") is None


@pytest.mark.skipif(not HAS_MODELS, reason="модели TTS не установлены")
def test_supertonic_synthesizes_pcm() -> None:
    registry = VoiceRegistry()
    t0 = time.time()
    pcm = registry.synthesize_pcm("f1", "Привет, это проверка.")
    elapsed = time.time() - t0
    assert len(pcm) > OUTPUT_RATE  # больше секунды звука
    assert len(pcm) % 2 == 0
    print(f"supertonic f1: {pcm16_duration(pcm):.2f}s audio за {elapsed:.2f}s")


@pytest.mark.skipif(not HAS_MODELS, reason="модели TTS не установлены")
def test_piper_synthesizes_pcm_and_respects_stop() -> None:
    registry = VoiceRegistry()
    t0 = time.time()
    pcm = registry.synthesize_pcm("natasha", "Привет, это проверка.")
    elapsed = time.time() - t0
    assert len(pcm) > OUTPUT_RATE // 2
    print(f"piper natasha: {pcm16_duration(pcm):.2f}s audio за {elapsed:.2f}s")

    stop = threading.Event()
    stop.set()
    stopped_pcm = registry.synthesize_pcm("natasha", "Привет, это проверка.", stop)
    assert stopped_pcm == b""


def test_synthesize_unknown_voice_raises() -> None:
    registry = VoiceRegistry()
    with pytest.raises(ValueError):
        registry.synthesize_pcm("no_such_voice", "привет")
